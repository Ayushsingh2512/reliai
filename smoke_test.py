import httpx
import asyncio

async def main():
    async with httpx.AsyncClient() as client:
        for label, url, is_json in (
            ("API Gateway /health", "http://127.0.0.1:8080/health", True),
            ("Gateway -> User Service", "http://127.0.0.1:8080/api/users/1", True),
            ("Gateway -> Order Service", "http://127.0.0.1:8080/api/orders/A100", True),
            ("Prometheus scrape metrics on API Gateway", "http://127.0.0.1:8080/metrics", False),
        ):
            print(f"Checking {label}...")
            res = await client.get(url)
            res.raise_for_status()
            print(res.status_code, res.json() if is_json else res.text.split("\n")[:2])

if __name__ == "__main__":
    asyncio.run(main())
