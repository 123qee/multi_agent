"""连通性测试：通义千问 qwen3.7-plus。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llm import get_llm_client


def main() -> None:
    client = get_llm_client()
    print(f"model={client.model}")
    print(f"api_url={client.api_url}")
    reply = client.chat(
        [{"role": "user", "content": "你好，请用一句话介绍你自己，并说明你是通义千问。"}]
    )
    print("reply:", reply)


if __name__ == "__main__":
    main()
