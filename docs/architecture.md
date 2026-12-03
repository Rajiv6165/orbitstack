# OrbitStack Architecture & Design

OrbitStack is built as a cloud-native microservices platform demonstrating production patterns across API design, authentication, event-driven messaging, data isolation, and Kubernetes orchestration.

---

## 1. System Architecture

The diagram below illustrates the component topology, showing client traffic entering through the **NGINX Ingress Controller**, routing to backend services and the frontend client, and communicating with isolated storage and messaging layers.

```mermaid
flowchart TD
    subgraph External["Client & Gateway Layer"]
        Client["Client Browser / Mobile"]
        Ingress["NGINX Ingress Controller (Port 80/443)"]
    end

    subgraph Presentation["Frontend Layer"]
        Frontend["frontend (React 18 + Vite)\nPort 3000 / 80"]
    end

    subgraph Services["Microservices Layer"]
        AuthSvc["auth-service (FastAPI)\nPort 8001"]
        CatalogSvc["catalog-service (FastAPI)\nPort 8002"]
        OrderSvc["order-service (FastAPI)\nPort 8003"]
        NotifySvc["notification-service (FastAPI)\nPort 8004"]
    end

    subgraph Observability["Observability Layer"]
        Jaeger["Jaeger All-in-One\n(OTLP gRPC Port 4317 / UI Port 16686)"]
    end

    subgraph Pooling["Connection Pooling Layer"]
        PgBouncer["PgBouncer (Transaction Mode)\nPort 6432"]
    end

    subgraph Persistence["Data & Messaging Layer"]
        AuthDB[("PostgreSQL\n(auth_db)")]
        CatalogDB[("PostgreSQL\n(catalog_db)")]
        OrderDB[("PostgreSQL\n(order_db)")]
        RedisDB[("Redis 7\n(Pub/Sub Channel)")]
    end

    %% Client and Ingress Connections
    Client -->|HTTP / HTTPS| Ingress
    Ingress -->|/| Frontend
    Ingress -->|/api/auth| AuthSvc
    Ingress -->|/api/catalog| CatalogSvc
    Ingress -->|/api/orders| OrderSvc
    Ingress -->|/api/notification| NotifySvc

    %% Service to Observability (OpenTelemetry OTLP)
    AuthSvc -.->|OTLP gRPC / Port 4317| Jaeger
    CatalogSvc -.->|OTLP gRPC / Port 4317| Jaeger
    OrderSvc -.->|OTLP gRPC / Port 4317| Jaeger
    NotifySvc -.->|OTLP gRPC / Port 4317| Jaeger

    %% Service to Connection Pooler
    AuthSvc -->|SQLModel / Port 6432| PgBouncer
    CatalogSvc -->|SQLModel / Port 6432| PgBouncer
    OrderSvc -->|SQLModel / Port 6432| PgBouncer

    %% PgBouncer to Backend Databases
    PgBouncer -->|auth_db / Port 5432| AuthDB
    PgBouncer -->|catalog_db / Port 5432| CatalogDB
    PgBouncer -->|order_db / Port 5432| OrderDB

    %% Inter-Service & Event Communications
    OrderSvc -->|POST /auth/validate| AuthSvc
    OrderSvc -->|GET & PATCH /products| CatalogSvc
    OrderSvc -->|Atomic Commit: order + outbox| OrderDB
    OrderSvc -.->|Outbox Background Publisher| RedisDB
    RedisDB -->|SUBSCRIBE order.created| NotifySvc
```

---

## 2. Order Placement Sequence Diagram

The sequence diagram below details the synchronous inter-service orchestration, atomic persistence via the **Transactional Outbox Pattern**, and asynchronous background event publishing during an order placement call (`POST /orders`).

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant Ingress as NGINX Ingress
    participant OrderSvc as order-service
    participant AuthSvc as auth-service
    participant CatalogSvc as catalog-service
    participant OrderDB as PostgreSQL (order_db)
    participant Redis as Redis Pub/Sub
    participant NotifySvc as notification-service

    Client->>Ingress: POST /api/orders (Authorization: Bearer <token>)
    Ingress->>OrderSvc: POST /orders (headers & payload)
    
    rect rgb(240, 248, 255)
        note right of OrderSvc: Step 1: JWT Validation
        OrderSvc->>AuthSvc: POST /auth/validate { token }
        AuthSvc-->>OrderSvc: 200 OK { valid: true, email: user@domain.com }
    end

    rect rgb(255, 250, 240)
        note right of OrderSvc: Step 2: Stock Check & Reserve
        OrderSvc->>CatalogSvc: GET /products/{id}
        CatalogSvc-->>OrderSvc: 200 OK { stock: 10, price: 29.99 }
        OrderSvc->>CatalogSvc: PATCH /products/{id}/stock { quantity: -qty }
        CatalogSvc-->>OrderSvc: 200 OK { stock: 10 - qty }
    end

    rect rgb(245, 255, 245)
        note right of OrderSvc: Step 3: Transactional Outbox (Atomic DB Commit)
        OrderSvc->>OrderDB: BEGIN TRANSACTION
        OrderSvc->>OrderDB: INSERT INTO "order" (product_id, qty, customer_email, total_price, status)
        OrderSvc->>OrderDB: INSERT INTO "outbox" (event_type, payload, status='pending')
        OrderDB-->>OrderSvc: COMMIT TRANSACTION (Both entities saved atomically)
        OrderSvc-->>Ingress: 201 Created { id: 1042, status: "confirmed" }
        Ingress-->>Client: 201 Created { id: 1042, status: "confirmed" }
    end

    par Asynchronous Outbox Publisher & Notification Delivery
        note over OrderSvc, Redis: Background Task with Retry & Exponential Backoff
        OrderSvc->>OrderDB: SELECT * FROM outbox WHERE status='pending'
        OrderDB-->>OrderSvc: Pending events list
        OrderSvc->>Redis: PUBLISH order.created { order_id, email, total }
        OrderSvc->>OrderDB: UPDATE outbox SET status='published', published_at=NOW()
        Redis-->>NotifySvc: Message Event: order.created
        note right of NotifySvc: Process notification & log email dispatch
    end
```

---

## 3. Key Design Patterns

### Database-per-Service Isolation
Each microservice manages its own schema and database (`auth_db`, `catalog_db`, `order_db`). Services interact strictly via defined REST APIs or event contracts, eliminating direct cross-database queries.

### Transactional Outbox Pattern & Reliable Event Publishing
To prevent the classic **Dual-Write Problem**, `order-service` implements the Transactional Outbox Pattern:
- **The Problem**: In a distributed system, writing to a database and publishing an event to a message broker (Redis) are two separate network operations. If Redis is unavailable, restarting, or encounters a network partition when an order is saved, publishing directly fails. If the application ignores the failure, the event is permanently lost; if it rolls back the database, valid orders are rejected due to transient messaging glitches.
- **The Solution**:
  1. **Atomic Local Transaction**: When an order is placed, `order-service` writes both the `Order` entity and an `Outbox` record (`event_type="order.created"`, JSON payload, `status="pending"`, `retry_count=0`) inside the **exact same database transaction**. Either both persist or neither does.
  2. **Decoupled Background Publisher**: An asynchronous background task (`OutboxPublisher`) runs in `order-service`'s lifespan. It polls unpublished rows (`status="pending"`) from the database, publishes each event to Redis Pub/Sub, and upon successful transmission updates the row to `status="published"` with a `published_at` timestamp.
  3. **Event-Driven Wakeup (`notify`)**: To avoid polling latency under normal operation, `place_order` signals an internal `asyncio.Event` upon transaction commit, prompting the publisher to dispatch the event immediately (< 1ms).
  4. **Retry with Exponential Backoff**: If Redis is unreachable, the publisher catches the connection error, increments `retry_count`, records `last_error`, and calculates exponential backoff ($2^{\text{retry}-1}$ seconds, capped at 60s) stored in `next_retry_at`. The polling loop backs off gracefully to avoid saturating CPU and connection pools during broker outages. Once Redis recovers, all pending outbox events are dispatched and marked published.

### At-Least-Once Delivery Trade-Off & Consumer Idempotency
Guaranteed event publishing via the Transactional Outbox pattern introduces the fundamental trade-off of **At-Least-Once Delivery**:
- **Why Duplicates Occur**: The publisher can successfully deliver a message to Redis, but experience a process crash, network partition, or database timeout before completing `UPDATE outbox SET status='published'`. Upon recovery or retry, the publisher will re-read the still-pending outbox row and republish the event to Redis.
- **Consumer Idempotency Obligation**: Because at-least-once delivery guarantees that every event is delivered *at least once* (never lost), consumers must be designed to be idempotent:
  - Downstream consumers (such as `notification-service`) must handle duplicate event deliveries gracefully without sending duplicate user emails or generating duplicate side effects.
  - **Idempotency Key Strategy**: Consumers extract the event's unique `request_id` or `order_id` and maintain an idempotency record (e.g. Redis `SET <key> EX 86400 NX` or an `idempotency_keys` database table). If an incoming message key already exists, the consumer safely acknowledges and skips re-processing.

### Unified Ingress Routing & Rate Limiting
External traffic is routed through the NGINX Ingress controller using declarative path rules (`/api/auth`, `/api/catalog`, `/api/orders`, `/api/notification`, `/`), providing a single gateway for the entire platform. IP-based rate limiting annotations (`nginx.ingress.kubernetes.io/limit-rpm`) protect authentication endpoints (`/api/auth/login`, `/api/auth/register`) at 100 req/min to prevent brute-force attacks, while enforcing a 300 req/min limit on all other `/api/*` routes.

### Distributed Tracing & Structured JSON Logging
All 4 microservices produce single-line JSON logs via `python-json-logger`. An `X-Request-ID` correlation header is automatically generated or preserved by `RequestTracingMiddleware` and propagated across inter-service HTTP requests (`order-service` $\rightarrow$ `auth-service`, `catalog-service`) and Redis event payloads (`notification-service`), enabling end-to-end trace visibility for every request.

### Connection Pooling with PgBouncer (Transaction Pooling Mode)
OrbitStack deploys **PgBouncer** as a dedicated connection pooler in front of PostgreSQL, running in **transaction pooling mode** (`pool_mode = transaction`):
- **Problem Solved**: PostgreSQL spawns an operating system process per connection, consuming approximately 10 MB of RAM per connection alongside process context-switching overhead. As Kubernetes pods scale dynamically (e.g. `catalog-service` scaling from 2 to 10 pods via HPA), hundreds of persistent client connections can easily saturate PostgreSQL's `max_connections` limit.
- **Transaction Pooling Mechanism**: Client pods maintain lightweight connections to PgBouncer. PgBouncer leases a physical PostgreSQL backend connection only for the lifespan of an active database transaction, immediately returning the backend connection to the pool upon `COMMIT` or `ROLLBACK`.
- **Prepared Statement Compatibility**:
  - Because transaction pooling may route successive transactions from the same client to different backend PostgreSQL processes, session-level named prepared statements will fail if referenced across connections (`prepared statement does not exist`).
  - Drivers that cache named prepared statements (such as `asyncpg`) must explicitly disable prepared statement caching (`statement_cache_size=0`, `prepared_statement_cache_size=0`).
  - `psycopg2` executes parameterized queries via unnamed prepared statements (`PQexecParams`), which are inherently stateless and natively compatible with PgBouncer transaction pooling.
  - SQLModel/SQLAlchemy engines are configured with `pool_pre_ping=True` to detect dropped or idle sockets before checkout, and `pool_recycle=300` to prevent stale socket accumulation.
  - PgBouncer enforces `server_reset_query = DISCARD ALL` to guarantee clean session state between pooled transactions, and `ignore_startup_parameters = extra_float_digits` to prevent connection negotiation failures.

---

## 4. Scaling with Database Read Replicas (Catalog Service)

At larger production scale, `catalog-service` exhibits a classic read-intensive workload profile where product browsing, search queries, and item detail views account for over 95% of database operations, while writes (catalog imports, inventory adjustments) represent less than 5%. 

Under traffic surges, scaling `catalog-service` from 2 to 10 pods via Kubernetes HPA creates high read concurrency that can saturate the CPU, disk I/O, and buffer cache of a single PostgreSQL primary. The PgBouncer pooling architecture extends seamlessly to support **PostgreSQL Read Replicas** with read-write splitting.

### 4.1 Topology & Dual-Pool Architecture

Rather than connecting all services and replicas to a single database node, PostgreSQL is configured in a **Primary-Follower** topology using streaming replication. PgBouncer manages distinct connection pools for read-write and read-only traffic:

```mermaid
flowchart TD
    subgraph AppLayer["Catalog Service Pods (HPA: 2-10 Replicas)"]
        Pod1["catalog-service Pod 1"]
        Pod2["catalog-service Pod 2"]
        PodN["catalog-service Pod N"]
    end

    subgraph Pooler["PgBouncer Connection Pooler (Port 6432)"]
        WritePool["Primary Pool\n(catalog_db_primary)\nTransaction Mode"]
        ReadPool["Replica Pool\n(catalog_db_replica)\nTransaction Mode"]
    end

    subgraph DBCluster["PostgreSQL Storage Cluster"]
        PGPrimary[("PostgreSQL Primary (Leader)\nRead / Write\nPort 5432")]
        Replica1[("PostgreSQL Replica 1 (Follower)\nStreaming Replication (Read-Only)")]
        Replica2[("PostgreSQL Replica 2 (Follower)\nStreaming Replication (Read-Only)")]
        ReplicaService["K8s Headless Service\n(postgres-ro.orbitstack.svc)"]
    end

    %% Application to PgBouncer Pools
    Pod1 -->|POST / PATCH (Writes)| WritePool
    Pod1 -->|GET (Reads)| ReadPool
    Pod2 -->|POST / PATCH (Writes)| WritePool
    Pod2 -->|GET (Reads)| ReadPool
    PodN -->|POST / PATCH (Writes)| WritePool
    PodN -->|GET (Reads)| ReadPool

    %% PgBouncer to Database Nodes
    WritePool -->|Read / Write Traffic| PGPrimary
    ReadPool -->|Load-Balanced Read Traffic| ReplicaService
    ReplicaService --> Replica1
    ReplicaService --> Replica2

    %% Replication Stream
    PGPrimary -.->|Streaming Replication (WAL)| Replica1
    PGPrimary -.->|Streaming Replication (WAL)| Replica2
```

### 4.2 PgBouncer Configuration for Read Replicas

PgBouncer routes traffic to the appropriate backend by defining distinct database aliases in `pgbouncer.ini`:

```ini
[databases]
; Write pool pointing directly to the PostgreSQL Primary
catalog_db_primary = host=postgres-primary.orbitstack.svc.cluster.local port=5432 dbname=catalog_db pool_mode=transaction max_db_connections=30

; Read pool pointing to the load-balanced Kubernetes Service for Read Replicas
catalog_db_replica = host=postgres-ro.orbitstack.svc.cluster.local port=5432 dbname=catalog_db pool_mode=transaction max_db_connections=100

[pgbouncer]
listen_port = 6432
listen_addr = 0.0.0.0
auth_type = scram-sha-256
auth_file = /etc/pgbouncer/userlist.txt
pool_mode = transaction
server_reset_query = DISCARD ALL
ignore_startup_parameters = extra_float_digits
```

### 4.3 Application-Layer Read/Write Splitting

In `catalog-service`, database connections are segregated into two dedicated engines or session dependencies:

1. **Environment Variables**:
   ```bash
   DATABASE_WRITE_URL=postgresql://postgres:<password>@pgbouncer:6432/catalog_db_primary
   DATABASE_READ_URL=postgresql://postgres:<password>@pgbouncer:6432/catalog_db_replica
   ```

2. **FastAPI Dependency Injection**:
   ```python
   # services/catalog-service/app/db/session.py
   write_engine = create_engine(DATABASE_WRITE_URL, pool_pre_ping=True, pool_recycle=300)
   read_engine = create_engine(DATABASE_READ_URL, pool_pre_ping=True, pool_recycle=300)

   def get_read_session():
       """Yields a session targeting read replicas for queries."""
       with Session(read_engine) as session:
           yield session

   def get_write_session():
       """Yields a session targeting the primary for mutations."""
       with Session(write_engine) as session:
           yield session
   ```

3. **Endpoint Routing**:
   - `GET /products/` and `GET /products/{id}` consume `get_read_session`, offloading query traffic to the replicas.
   - `POST /products/` and `PATCH /products/{id}/stock` consume `get_write_session`, executing mutations on the primary.

4. **Transparent SQLAlchemy Routing Session**:
   Alternatively, a custom SQLAlchemy `Session` subclass (`RoutingSession`) overrides `get_bind(mapper, clause)` to inspect whether the incoming SQL expression is a `SELECT` vs. an `INSERT`/`UPDATE`/`DELETE`, routing automatically without endpoint-level refactoring.

### 4.4 Consistency & Replication Lag Mitigation

- **Read-After-Write Consistency**: When an order reserves inventory via `PATCH /products/{id}/stock`, immediate verification reads within the same request lifecycle or within a short time window ($\le 2$ seconds) are pinned to the primary engine to prevent dirty reads caused by asynchronous WAL replication lag.
- **Replica Lag Health Checking**: Kubernetes readiness probes on the `postgres-ro` service query `pg_stat_replication` (`replay_lag_bytes` and `replay_lag_seconds`). If a replica lags behind the primary by more than a defined threshold (e.g., 500 ms or 16 MB WAL), the probe fails and Kubernetes automatically removes the replica from the service endpoint until it catches up.
- **Graceful Failover**: If the primary instance fails, automated orchestrators (such as Patroni or cloud-managed multi-AZ failover) promote a replica to primary and update the DNS or PgBouncer upstream host dynamically without requiring application pod redeployment.

---

## 5. Distributed Tracing & Jaeger Operations

OrbitStack implements end-to-end distributed tracing across all four microservices using **OpenTelemetry (OTel)**, exporting standard OTLP telemetry to a **Jaeger All-in-One** collector.

### 5.1 Telemetry Architecture

Every microservice automatically instruments its complete request and query path:
- **FastAPI Instrumentation (`FastAPIInstrumentor`)**: Automatically extracts inbound W3C `traceparent` context and records server spans (`POST /orders/`, `POST /auth/validate`, `GET /products/{id}`). A server request hook inspects `X-Request-ID` and sets span attributes `request_id` and `x_request_id`.
- **HTTPX Client Instrumentation (`HTTPXClientInstrumentor`)**: Intercepts outbound inter-service HTTP calls (`order-service` calling `auth-service` and `catalog-service`), injects `traceparent` headers into outbound requests, and generates client spans.
- **SQLAlchemy Instrumentation (`SQLAlchemyInstrumentor`)**: Wraps database engines (`auth_db`, `catalog_db`, `order_db`), generating child spans for SQL statements (`SELECT`, `INSERT`, `UPDATE`) with execution duration and statement details.
- **OTLP gRPC Exporter (`OTLPSpanExporter`)**: Emits batches of completed spans asynchronously via OTLP gRPC on port `4317` to Jaeger (`http://jaeger:4317`).

```mermaid
flowchart LR
    subgraph Services["Microservices"]
        OrderSvc["order-service\n(FastAPI + HTTPX + SQLAlchemy)"]
        AuthSvc["auth-service\n(FastAPI + SQLAlchemy)"]
        CatalogSvc["catalog-service\n(FastAPI + SQLAlchemy)"]
    end

    subgraph JaegerCollector["Jaeger All-in-One"]
        OTLPReceiver["OTLP Receiver\n(:4317 gRPC / :4318 HTTP)"]
        TraceStorage["In-Memory Trace Store"]
        JaegerUI["Jaeger Web UI\n(:16686)"]
        OTLPReceiver --> TraceStorage
        TraceStorage --> JaegerUI
    end

    OrderSvc -->|1. POST /orders/| OrderSvc
    OrderSvc -->|2. HTTP Call + traceparent| AuthSvc
    OrderSvc -->|3. HTTP Call + traceparent| CatalogSvc
    OrderSvc -.->|OTLP Spans| OTLPReceiver
    AuthSvc -.->|OTLP Spans| OTLPReceiver
    CatalogSvc -.->|OTLP Spans| OTLPReceiver
```

### 5.2 Accessing the Jaeger UI

#### Local Docker Compose
Open your browser and navigate to:
```
http://localhost:16686
```

#### Kubernetes Cluster
Port-forward the Jaeger service to your local workstation:
```bash
kubectl port-forward -n orbitstack svc/jaeger 16686:16686
```
Then access `http://localhost:16686` in your browser.

---

### 5.3 Finding the Order Trace (`auth` $\rightarrow$ `catalog` $\rightarrow$ `order`)

When a client places an order (`POST /orders/`), `order-service` orchestrates downstream calls to `auth-service` and `catalog-service`. OpenTelemetry links these operations into a single distributed trace.

#### Step 1: Open the Search Pane
In the Jaeger UI header, ensure you are on the **Search** tab.

#### Step 2: Select the Originating Service
- In the **Service** dropdown, select `order-service`.
- In the **Operation** dropdown, select `POST /orders/` (or leave as `all`).

#### Step 3: Filter by `X-Request-ID` or Tags (Log-Trace Correlation)
To locate the exact trace corresponding to a specific request log line:
1. In your service logs, locate the `request_id` field (e.g. `req-4a8b2c9d1e3f`):
   ```json
   {"timestamp": "2026-11-21T18:30:00Z", "level": "INFO", "service": "order-service", "message": "HTTP Request Completed", "request_id": "req-4a8b2c9d1e3f", "status_code": 201}
   ```
2. In Jaeger's **Tags** search input, enter:
   ```text
   request_id=req-4a8b2c9d1e3f
   ```
   *(Or alternatively: `http.status_code=201` or `x_request_id=req-4a8b2c9d1e3f`)*
3. Click **Find Traces**.

#### Step 4: Inspect the Distributed Trace Hierarchy
Click on the matched trace to view its detailed waterfall span timeline. A typical order placement displays the following coordinated hierarchy across 3 microservices and their database engines:

```text
order-service: POST /orders/ (Root Span)
│
├── order-service: POST http://auth-service:8000/auth/validate (HTTPX Client Span)
│   └── auth-service: POST /auth/validate (FastAPI Server Span)
│       └── auth-service: SELECT user.id, user.email, ... (SQLAlchemy DB Span)
│
├── order-service: GET http://catalog-service:8000/products/1 (HTTPX Client Span)
│   └── catalog-service: GET /products/{product_id} (FastAPI Server Span)
│       └── catalog-service: SELECT product.id, product.stock, ... (SQLAlchemy DB Span)
│
├── order-service: PATCH http://catalog-service:8000/products/1/stock (HTTPX Client Span)
│   └── catalog-service: PATCH /products/{product_id}/stock (FastAPI Server Span)
│       ├── catalog-service: SELECT product.id, ... (SQLAlchemy DB Span)
│       └── catalog-service: UPDATE product SET stock=... (SQLAlchemy DB Span)
│
└── order-service: INSERT INTO orders (product_id, quantity, ...) (SQLAlchemy DB Span)
```

#### Step 5: Trace & Log Correlation Verification
Click on any span (such as `order-service: POST /orders/` or `auth-service: POST /auth/validate`) and expand the **Tags** section:
- `request_id`: Displays the exact `req-...` identifier matching the application JSON logs.
- `x_request_id`: Displays the propagated HTTP header.
- `http.method`: `POST` / `GET` / `PATCH`.
- `http.status_code`: `200` / `201`.
- `db.system`: `postgresql`.
- `db.statement`: Parametrized SQL statement executed on the database.

---

## 6. GitOps Continuous Delivery (Argo CD + Kustomize)

OrbitStack uses a **pull-based GitOps** deployment model powered by **Argo CD** and **Kustomize**, eliminating direct SSH access or long-lived cluster credentials in CI pipelines.

### 6.1 GitOps Delivery Flow

```mermaid
flowchart LR
    Dev["Developer"] -->|1. Push code to main| GHRepo["GitHub Repository\n(Rajiv6165/orbitstack)"]
    GHRepo -->|2. Trigger Deploy workflow| CI["GitHub Actions\n(build-and-push)"]
    CI -->|3. Build & push images\n(:sha & :latest)| GHCR["GitHub Container Registry\n(ghcr.io)"]
    CI -->|4. kustomize edit set image\n& commit [skip ci]| Overlay["k8s/overlays/staging\n(kustomization.yaml)"]
    Overlay -.->|Stored in| GHRepo

    subgraph K3s["AWS EC2 k3s Cluster"]
        ArgoCD["Argo CD Controller\n(ns: argocd)"]
        OrbitNS["orbitstack Namespace\n(Deployments, Services, Ingress)"]
        ArgoCD -->|5. Poll / watch main\nk8s/overlays/staging| GHRepo
        ArgoCD -->|6. Kustomize render &\nautomated sync + self-heal| OrbitNS
        OrbitNS -->|7. Pull SHA-pinned images| GHCR
    end
```

### 6.2 How It Works

1. **CI Builds & Commits Desired State ([`.github/workflows/deploy.yml`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/.github/workflows/deploy.yml))**:
   - The `build-and-push` matrix builds Docker images for all 5 components (`auth-service`, `catalog-service`, `order-service`, `notification-service`, `frontend`) and pushes them to `ghcr.io` tagged with `${{ github.sha }}` and `latest`.
   - The `update-gitops-overlay` job runs `kustomize edit set image` in `k8s/overlays/staging` (or `prod` via `workflow_dispatch`) and commits the updated `kustomization.yaml` with `[skip ci]` to prevent recursive workflow runs.
2. **Argo CD Bootstrap ([`terraform/ec2_k3s.tf`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/terraform/ec2_k3s.tf))**:
   - During EC2 instance provisioning, `user_data` installs Helm and bootstraps Argo CD into the `argocd` namespace via `helm upgrade --install argocd argo/argo-cd`, then registers [`k8s/argocd/application-staging.yaml`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/k8s/argocd/application-staging.yaml).
3. **Automated Sync & Self-Heal ([`k8s/argocd/application-staging.yaml`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/k8s/argocd/application-staging.yaml))**:
   - `orbitstack-staging` watches `k8s/overlays/staging` on `main`.
   - `automated.prune: true` removes orphaned resources deleted from Git, and `automated.selfHeal: true` automatically reverts manual out-of-band `kubectl` edits so the live cluster continuously converges to Git state.

