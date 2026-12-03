# OrbitStack 🚀

[![CI](https://github.com/Rajiv6165/orbitstack/actions/workflows/ci.yml/badge.svg)](https://github.com/Rajiv6165/orbitstack/actions/workflows/ci.yml)
[![Deploy](https://github.com/Rajiv6165/orbitstack/actions/workflows/deploy.yml/badge.svg)](https://github.com/Rajiv6165/orbitstack/actions/workflows/deploy.yml)

> A cloud-native, production-ready microservices e-commerce platform built with FastAPI, PostgreSQL, Redis, React 18, Vite, Three.js, Docker, Kubernetes, and Terraform.

---

## 📚 Table of Contents

- [🎬 Live Demo](#-live-demo)
- [🏛️ System Architecture](#️-system-architecture)
- [🔄 Order Placement Sequence Flow](#-order-placement-sequence-flow)
- [💰 Infrastructure as Code (Terraform)](#-infrastructure-as-code-terraform-in-terraform)
- [☸️ Kubernetes Deployment (`/k8s`)](#-kubernetes-deployment-k8s)
- [🛠️ Production Operations Manual (`/docs/operations.md`)](#️-production-operations-manual-docsoperationsmd)
- [📊 Cluster Observability & Monitoring (`/monitoring`)](#-cluster-observability--monitoring-monitoring)
- [📦 Services Overview](#-services-overview)
- [🔌 API Reference & Rate Limits](#-api-reference--rate-limits)
- [🛠️ Technology Stack](#-technology-stack)
- [🚀 Quickstart & Local Development (Docker Compose)](#-quickstart--local-development-docker-compose)
- [📄 License](#-license)

---

## 🎬 Live Demo

| 3D Storefront Hero | Mission Control Walkthrough |
| :---: | :---: |
| ![3D Storefront Hero Demo](docs/assets/demo-hero.gif) | ![Mission Control Walkthrough](docs/assets/demo-mission-control.gif) |
| *Interactive 3D component topology & live ordering* | *Real-time metrics, node graph, & system topology* |

> *Note: Place recorded walkthrough GIFs in `docs/assets/demo-hero.gif` and `docs/assets/demo-mission-control.gif`.*

---

## 🏛️ System Architecture

OrbitStack is engineered with a **database-per-service** pattern and **event-driven asynchronous messaging**. Full design details are documented in [`docs/architecture.md`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/docs/architecture.md).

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
    OrderSvc -->|PUBLISH order.created| RedisDB
    RedisDB -->|SUBSCRIBE order.created| NotifySvc
```

---

## 🔄 Order Placement Sequence Flow

When a client places an order, `order-service` orchestrates JWT validation with `auth-service`, verifies and decrements stock with `catalog-service`, commits the order record, and emits an asynchronous `order.created` event over Redis to `notification-service`.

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
        note right of OrderSvc: Step 3: Persist Order
        OrderSvc->>OrderDB: INSERT INTO order (product_id, qty, price, status)
        OrderDB-->>OrderSvc: Commit Successful (order_id: #1042)
    end

    rect rgb(255, 240, 245)
        note right of OrderSvc: Step 4: Event Publication
        OrderSvc->>Redis: PUBLISH order.created { order_id, email, total }
        OrderSvc-->>Ingress: 201 Created { id: 1042, status: "confirmed" }
        Ingress-->>Client: 201 Created { id: 1042, status: "confirmed" }
    end

    par Asynchronous Notification Processing
        Redis-->>NotifySvc: Message Event: order.created
        note right of NotifySvc: Process notification & log email dispatch
    end
```

---

## 💰 Infrastructure as Code (Terraform in `/terraform`)

OrbitStack provides declarative AWS infrastructure in `/terraform` using **k3s on EC2** to avoid the high fixed cost of managed EKS control planes ($73/month control plane fee alone).

### Cost Comparison & Teardown

| Architecture | Hourly Cost | Monthly Cost (24/7) | Ideal For |
|--------------|-------------|---------------------|-----------|
| **OrbitStack k3s (t3.medium EC2)** | **~$0.0416 / hr** | **~$30.00 / mo** | Live Demos, Portfolio, Staging |
| **AWS EKS + Nodes** | ~$0.2000 / hr | ~$145.00 / mo | Multi-Team Enterprise Production |

> [!TIP]
> **Destroy when not demoing**: Run `terraform destroy` when you are done presenting. Spin it back up in ~3 minutes with `terraform apply`.

### Provisioning Workflow

```bash
cd terraform

# 1. Initialize Terraform provider and modules
terraform init

# 2. Review infrastructure plan
terraform plan

# 3. Provision AWS VPC, Subnets, Security Groups, IAM Roles, S3 State, & k3s EC2 Node
terraform apply

# 4. Fetch k3s kubeconfig for local kubectl control
scp -i <your-key.pem> ubuntu@$(terraform output -raw k3s_node_public_ip):/etc/rancher/k3s/k3s.yaml ~/.kube/config
sed -i '' "s/127.0.0.1/$(terraform output -raw k3s_node_public_ip)/g" ~/.kube/config

# 5. Teardown infrastructure to stop billing
terraform destroy
```

---

## ☸️ Kubernetes Deployment (`/k8s`)

OrbitStack organizes its hardened Kubernetes manifests in `/k8s` using **Kustomize**:
- **`k8s/base`**: Core namespace, ConfigMap, SealedSecret, PostgreSQL, PgBouncer, Redis, Jaeger, zero-trust `NetworkPolicy` rules, core service Deployments (`securityContext` hardened), and Ingress routes.
- **`k8s/overlays/staging`**: Single-replica services and reduced CPU/memory/storage limits for lightweight staging environments.
- **`k8s/overlays/prod`**: Full production topology including `HorizontalPodAutoscaler` (`catalog-service`, 2–10 replicas) and the `order-service-canary` deployment + canary ingress.

> [!TIP]
> **Production Operations & Incident Response**: For PostgreSQL backup/restore workflows (`pg_dump` / `psql`), manual service scaling (`kubectl scale`), and incident response runbooks, see [`docs/operations.md`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/docs/operations.md).

### Quick Minikube Deploy (Kustomize)

```bash
# Start minikube with ingress enabled
minikube start --cpus=4 --memory=8192
minikube addons enable ingress
minikube addons enable metrics-server

# Build images in minikube's Docker daemon
eval $(minikube docker-env)
docker build -t orbitstack/auth-service:latest ./services/auth-service
docker build -t orbitstack/catalog-service:latest ./services/catalog-service
docker build -t orbitstack/order-service:latest ./services/order-service
docker build -t orbitstack/notification-service:latest ./services/notification-service
docker build -t orbitstack/frontend:latest ./frontend

# Deploy staging overlay (1 replica per service, lower resource limits)
kubectl apply -k k8s/overlays/staging

# Or deploy production overlay (full replicas, HPA, and order-service canary)
kubectl apply -k k8s/overlays/prod

# Verify pods & HPA
kubectl get pods -n orbitstack -w
kubectl get hpa -n orbitstack
```

---

## 📊 Cluster Observability & Monitoring (`/monitoring`)

OrbitStack includes a production monitoring stack powered by **kube-prometheus-stack** (Prometheus, Grafana, and Alertmanager) with pre-configured rules and custom dashboards.

### 1. Install kube-prometheus-stack via Helm

```bash
# Add prometheus-community helm repository
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update

# Install kube-prometheus-stack with OrbitStack values
helm install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --namespace monitoring \
  --create-namespace \
  -f monitoring/values.yaml

# Apply standalone Alertmanager PrometheusRule CRD
kubectl apply -f monitoring/alertmanager-rules.yaml
```

### 2. Access Grafana

```bash
# Port-forward Grafana service
kubectl port-forward svc/kube-prometheus-stack-grafana 3000:80 -n monitoring
```
- **URL**: `http://localhost:3000`
- **Username**: `admin`
- **Password**: `admin` (configured in `monitoring/values.yaml`)

### 3. Import Custom Grafana Dashboard

1. Log into Grafana at `http://localhost:3000`.
2. Navigate to **Dashboards** → **Import** (or `+` menu → **Import**).
3. Click **Upload dashboard JSON file** and select [`monitoring/grafana-dashboard.json`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/monitoring/grafana-dashboard.json).
4. Select `Prometheus` as the datasource and click **Import**.

**Dashboard Panels Included**:
- **Per-Service Request Rate**: Live throughput (`req/sec`) per backend microservice.
- **Per-Service p95 Latency**: 95th percentile HTTP response latency (`ms`).
- **Per-Service Error Rate**: Percentage of HTTP 5xx errors per service.
- **Pod CPU Usage**: Active CPU core usage per pod.
- **Pod Memory Usage**: Active memory footprint (`MiB`) per pod.

### 4. Alertmanager Rules

The monitoring stack includes an automated Alertmanager rule (`HighServiceErrorRate`):
- **Condition**: Triggers when any backend service's HTTP 5xx error rate exceeds **5%** over a **5-minute window**.
- **Rule Definition**: [`monitoring/alertmanager-rules.yaml`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/monitoring/alertmanager-rules.yaml)
```yaml
expr: (sum(rate(http_requests_total{status=~"5.."}[5m])) by (app) / sum(rate(http_requests_total[5m])) by (app)) * 100 > 5
for: 5m
```

### 5. Structured JSON Logging & Distributed Tracing (`X-Request-ID`)

All 4 backend microservices (`auth-service`, `catalog-service`, `order-service`, `notification-service`) emit standardized, single-line structured JSON logs using `python-json-logger` and context-bound request tracing middleware (`RequestTracingMiddleware`).

#### 🔍 End-to-End Tracing Flow

When an order placement request is received by `order-service`, OrbitStack propagates an `X-Request-ID` correlation header across HTTP calls and Redis event payloads:

```
[Client Request] ───> order-service (Generates / receives X-Request-ID: req-7f8a9b0c)
                           │
                           ├── HTTP POST /auth/validate ────────> auth-service (X-Request-ID: req-7f8a9b0c)
                           ├── HTTP GET & PATCH /products ──────> catalog-service (X-Request-ID: req-7f8a9b0c)
                           │
                           └── Redis PUBLISH order.created ─────> notification-service (payload.request_id: req-7f8a9b0c)
```

#### 📜 Standardized JSON Log Schema Example

```json
{
  "timestamp": "2026-07-25T23:00:00Z",
  "level": "INFO",
  "logger": "order-service.http",
  "message": "HTTP Request Completed",
  "service": "order-service",
  "request_id": "req-7f8a9b0c1234",
  "http_method": "POST",
  "http_path": "/orders/",
  "status_code": 201,
  "duration_ms": 45.12
}
```

Filtering logs by a single `request_id` allows DevOps and SREs to trace an entire distributed transaction across all 4 microservices in centralized log aggregation platforms (Datadog, Grafana Loki, AWS CloudWatch).

---

## 📦 Services Overview

| Service | Port | Description | Health Endpoint |
|---------|------|-------------|-----------------|
| `auth-service` | 8001 | JWT issuing (HS256), bcrypt password hashing | `/health` |
| `catalog-service` | 8002 | Product & inventory CRUD, stock management | `/health` |
| `order-service` | 8003 | Places orders: validates JWT → checks stock → persists → publishes event | `/health` |
| `notification-service` | 8004 | Subscribes to `order.created` Redis channel, logs email | `/health` |
| `frontend` | 3000 / 80 | React 18 + Vite + Three.js Storefront & Mission Control | `/health` |

---

## 🔌 API Reference & Rate Limits

For complete endpoint documentation, interactive Swagger UI links, and cURL examples, see [`API_REFERENCE.md`](file:///c:/Users/rajiv/OneDrive/Desktop/Projects/Main%20Projects/Orbitstack/API_REFERENCE.md).

OrbitStack's NGINX Ingress Controller enforces IP-based rate limiting using `nginx.ingress.kubernetes.io/limit-rpm` annotations to defend against brute-force credential attacks and service overload.

### 🛡️ Ingress Rate Limiting Rules

| Endpoint Pattern | Purpose | Rate Limit | Ingress Annotation |
|------------------|---------|------------|--------------------|
| `/api/auth/login`<br>`/api/auth/register` | Authentication & Account Registration (Brute-Force Protection) | **100 req/min** per IP | `nginx.ingress.kubernetes.io/limit-rpm: "100"` |
| All other `/api/*` routes | General API endpoints (`catalog`, `orders`, `notification`, `auth/validate`) | **300 req/min** per IP | `nginx.ingress.kubernetes.io/limit-rpm: "300"` |

---

### 🌐 API Endpoints Reference

#### 🔑 Auth Service (`/api/auth`)
*Ingress Policy: 100 req/min on login & register; 300 req/min on validate.*

- **`POST /api/auth/login`** *(Limit: 100 req/min)*
  - **Body**: `{ "email": "string", "password": "string" }`
  - **Response**: `{ "access_token": "string", "token_type": "bearer" }`
  - **Description**: Authenticates user credentials and issues a JWT token.

- **`POST /api/auth/register`** *(Limit: 100 req/min)*
  - **Body**: `{ "email": "string", "password": "string" }`
  - **Response**: `{ "access_token": "string", "token_type": "bearer" }`
  - **Description**: Registers a new user account in `auth_db` and issues a JWT token.

- **`POST /api/auth/validate`** *(Limit: 300 req/min)*
  - **Body**: `{ "token": "string" }`
  - **Response**: `{ "valid": true, "email": "string" }`
  - **Description**: Internal endpoint called by `order-service` to decode and validate bearer tokens.

#### 📦 Catalog Service (`/api/catalog`)
*Ingress Policy: 300 req/min per IP.*

- **`GET /api/catalog/products`** *(Limit: 300 req/min)*
  - **Response**: `Array<Product>`
  - **Description**: Fetches all available products from `catalog_db`.

- **`GET /api/catalog/products/{product_id}`** *(Limit: 300 req/min)*
  - **Response**: `Product`
  - **Description**: Retrieves a single product by ID.

- **`POST /api/catalog/products`** *(Limit: 300 req/min)*
  - **Body**: `{ "name": "string", "description": "string", "price": float, "stock": int }`
  - **Response**: `Product`
  - **Description**: Creates a new product catalog item.

- **`PATCH /api/catalog/products/{product_id}/stock`** *(Limit: 300 req/min)*
  - **Body**: `{ "quantity": int }` (positive to restock, negative to decrement)
  - **Response**: `Product`
  - **Description**: Internal stock adjustment endpoint invoked during order creation.

#### 🛒 Order Service (`/api/orders`)
*Ingress Policy: 300 req/min per IP.*

- **`POST /api/orders`** *(Limit: 300 req/min)*
  - **Header**: `Authorization: Bearer <token>`
  - **Body**: `{ "product_id": int, "quantity": int }`
  - **Response**: `{ "id": int, "product_id": int, "quantity": int, "total_price": float, "status": "string" }`
  - **Description**: Places an order: validates token via `auth-service`, checks and reserves stock via `catalog-service`, saves order in `order_db`, and publishes an `order.created` event to Redis.

- **`GET /api/orders/{order_id}`** *(Limit: 300 req/min)*
  - **Response**: `Order`
  - **Description**: Retrieves an existing order by ID.

#### 🔔 Notification Service (`/api/notification` / `/api/notify`)
*Ingress Policy: 300 req/min per IP.*

- **`GET /api/notification/health`** *(Limit: 300 req/min)*
  - **Response**: `{ "status": "ok", "service": "notification-service" }`
  - **Description**: Service health check. Background worker listens continuously to Redis `order.created` channel.

---

## 🛠️ Technology Stack

| Layer | Technology |
|-------|-----------|
| IaC | Terraform 1.5+ (AWS VPC, Subnets, SG, IAM, S3 Backend, k3s EC2) |
| Container Orchestration | Kubernetes (k8s) Manifests + HPA + Ingress + minikube |
| Frontend | React 18, TypeScript, Vite 8, Tailwind CSS v4, Three.js (R3F), Framer Motion |
| API Framework | FastAPI 0.111 |
| ORM | SQLModel (SQLAlchemy + Pydantic) |
| Connection Pooler | PgBouncer (Transaction Mode) |
| Database | PostgreSQL 16 |
| Messaging | Redis 7 pub/sub |
| Observability | prometheus-fastapi-instrumentator |

---

## 🚀 Quickstart & Local Development (Docker Compose)

### ⚡ Quickstart

Get OrbitStack microservices, databases, and frontend up and running locally:

```bash
# 1. Start all microservices, databases, and frontend locally
docker-compose up -d --build

# 2. Populate catalog-service with 20 realistic demo products (idempotent / safe to re-run)
python scripts/seed_demo_data.py

# 3. Open storefront in your browser
open http://localhost:3000
```

> [!NOTE]
> `python scripts/seed_demo_data.py` populates `catalog-service` with 20 realistic products (name, description, price, stock, sku) across 5 categories so the storefront displays a populated catalog on first run/demo. It is idempotent and safe to re-run.

### 🧪 End-to-End Integration Testing (`docker-compose.test.yml`)

Run the real end-to-end integration test suite hitting real backend containers:

```bash
# 1. Spin up backend microservices & infrastructure
docker compose -f docker-compose.test.yml up -d --build

# 2. Run the E2E order flow integration tests (register -> login -> create product -> place order -> stock check -> notification check)
pip install -r tests/integration/requirements.txt
pytest tests/integration/

# 3. Teardown test stack
docker compose -f docker-compose.test.yml down -v
```

---

## 📄 License

MIT
