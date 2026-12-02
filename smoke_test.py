import httpx
import asyncio

async def main():
    async with httpx.AsyncClient() as client:
        print("Checking API Gateway /health...")
        res = await client.get("http://127.0.0.1:8080/health")
        print(res.status_code, res.json())
        
        print("Checking Gateway -> User Service...")
        res = await client.get("http://127.0.0.1:8080/api/users/1")
        print(res.status_code, res.json())
        
        print("Checking Gateway -> Order Service...")
        res = await client.get("http://127.0.0.1:8080/api/orders/A100")
        print(res.status_code, res.json())
        
        print("Checking Prometheus scrape metrics on API Gateway...")
        res = await client.get("http://127.0.0.1:8080/metrics")
        print(res.status_code, res.text.split("\n")[:2])

if __name__ == "__main__":
    asyncio.run(main())
