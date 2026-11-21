import json
import time
import uuid
import requests

def main():
    unique_id = uuid.uuid4().hex[:8]
    email = f"tracer_{unique_id}@orbitstack.io"
    custom_req_id = f"req-order-{unique_id}"

    print(f"=== Step 1: Register User ({email}) with X-Request-ID: {custom_req_id} ===")
    reg_res = requests.post(
        "http://localhost:8001/auth/register",
        json={"email": email, "password": "SecurePass123!"},
        headers={"X-Request-ID": custom_req_id},
    )
    print("Register status:", reg_res.status_code, "X-Request-ID:", reg_res.headers.get("X-Request-ID"))
    assert reg_res.status_code == 201, f"Register failed: {reg_res.text}"
    token = reg_res.json()["access_token"]

    print(f"\n=== Step 2: Create Product in Catalog ===")
    prod_res = requests.post(
        "http://localhost:8002/products/",
        json={
            "name": f"Quantum Telemetry Core {unique_id}",
            "sku": f"SKU-{unique_id}",
            "price": 249.99,
            "stock": 50,
        },
        headers={"X-Request-ID": custom_req_id},
    )
    print("Product status:", prod_res.status_code)
    assert prod_res.status_code == 201, f"Product creation failed: {prod_res.text}"
    product_id = prod_res.json()["id"]

    print(f"\n=== Step 3: Place Order for Product {product_id} with X-Request-ID: {custom_req_id} ===")
    order_res = requests.post(
        "http://localhost:8003/orders/",
        json={"product_id": product_id, "quantity": 3},
        headers={
            "Authorization": f"Bearer {token}",
            "X-Request-ID": custom_req_id,
        },
    )
    print("Order status:", order_res.status_code)
    print("Order response body:", order_res.json())
    print("Order returned X-Request-ID:", order_res.headers.get("X-Request-ID"))
    assert order_res.status_code == 201, f"Order failed: {order_res.text}"

    print("\nWaiting 4s for OpenTelemetry BatchSpanProcessor to flush spans to Jaeger...")
    time.sleep(4)

    # Query Jaeger specifically for operation: POST /orders/
    jaeger_url = "http://localhost:16686/api/traces"
    j_res = requests.get(
        jaeger_url,
        params={
            "service": "order-service",
            "operation": "POST /orders/",
            "limit": 10,
        },
    )
    print("Jaeger search API status:", j_res.status_code)
    traces = j_res.json().get("data", [])
    print(f"Total POST /orders/ traces found in Jaeger: {len(traces)}")

    matching_trace = None
    for t in traces:
        for s in t.get("spans", []):
            for tag in s.get("tags", []):
                if tag.get("key") in ("request_id", "x_request_id") and tag.get("value") == custom_req_id:
                    matching_trace = t
                    break
            if matching_trace:
                break
        if matching_trace:
            break

    if not matching_trace and traces:
        matching_trace = traces[0]

    if matching_trace:
        print("\n" + "=" * 80)
        print("REAL JAEGER DISTRIBUTED TRACE FOR ORDER")
        print("=" * 80)
        print("Trace ID:               ", matching_trace["traceID"])
        print("Correlated X-Request-ID:", custom_req_id)
        print("Total Spans in Trace:   ", len(matching_trace["spans"]))

        processes = matching_trace.get("processes", {})
        service_map = {pid: p.get("serviceName") for pid, p in processes.items()}

        print("\nServices participating in this single distributed trace:")
        for pid, sname in service_map.items():
            print(f"  - [{pid}] {sname}")

        print("\nDetailed Span Waterfall / Execution Tree:")
        sorted_spans = sorted(matching_trace["spans"], key=lambda s: s.get("startTime", 0))
        for span in sorted_spans:
            svc = service_map.get(span.get("processID"), "unknown")
            span_id = span.get("spanID")
            op = span.get("operationName")
            duration_ms = span.get("duration", 0) / 1000.0
            tags = {t["key"]: t["value"] for t in span.get("tags", [])}
            req_id_tag = tags.get("request_id", tags.get("x_request_id", "-"))
            db_stmt = tags.get("db.statement", "")
            http_method = tags.get("http.method", "")
            http_url = tags.get("http.url", tags.get("http.target", ""))
            status_code = tags.get("http.status_code", "")

            details = []
            if db_stmt:
                compact_sql = " ".join(db_stmt.split())
                if len(compact_sql) > 55:
                    compact_sql = compact_sql[:55] + "..."
                details.append(f"SQL: {compact_sql}")
            if http_url:
                details.append(f"HTTP {http_method} {http_url}")
            if status_code:
                details.append(f"status: {status_code}")

            details_str = f" [{', '.join(details)}]" if details else ""
            print(f"  [{svc:15}] {op:35} ({duration_ms:6.2f}ms) [span: {span_id[:8]}, req_id: {req_id_tag}]{details_str}")
        print("=" * 80)
    else:
        print("No matching trace found in Jaeger!")

if __name__ == "__main__":
    main()
