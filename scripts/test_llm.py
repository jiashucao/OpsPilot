import asyncio

from opspilot.config import Settings
from opspilot.harness.llm.client import LLMClient


async def main():
    client = LLMClient(Settings())

    try:
        response = await client.chat(
            messages=[
                {
                    "role": "system",
                    "content": "你是一名微服务故障诊断专家。",
                },
                {
                    "role": "user",
                    "content": "Kubernetes 中 Pod 是什么？",
                },
            ]
        )

        print("模型回复：", response.message.content)
        print("Token 消耗：", response.usage)
        print("结束原因：", response.finish_reason)

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
