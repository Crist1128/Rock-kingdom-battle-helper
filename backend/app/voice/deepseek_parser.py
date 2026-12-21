"""可选 DeepSeek 结构化解析器。

模型只能在本地召回候选中选择，返回非法 JSON 或未知 ID 时由调用方降级本地解析。
"""

import json
from typing import Any

import requests

from app.core.config import settings


class DeepSeekParseError(ValueError):
    """DeepSeek 不可用或返回内容不符合契约。"""


class DeepSeekParser:
    """使用 OpenAI-compatible chat completions 接口做短文本归一。"""

    def parse(
        self, transcript: str, candidates: dict[str, list[dict[str, Any]]]
    ) -> dict[str, Any] | None:
        if not settings.deepseek_api_key:
            return None
        prompt = (
            "你是洛克王国伤害计算指令解析器。只输出 JSON，不要解释。"
            "只能从 candidates 中选择 id，不得创造新 id。字段：attacker_name、defender_name、"
            "skill_name、attacker_stat、defender_stat、power、stat_stage、confidence。"
            f"\n用户：{transcript}\n候选：{json.dumps(candidates, ensure_ascii=False)}"
        )
        try:
            response = requests.post(
                f"{settings.deepseek_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.deepseek_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.deepseek_model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=settings.deepseek_timeout_seconds,
            )
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise DeepSeekParseError("DeepSeek 返回的不是 JSON 对象")
            return parsed
        except (requests.RequestException, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise DeepSeekParseError(f"DeepSeek 解析失败：{exc}") from exc
