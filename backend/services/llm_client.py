"""Pluggable LLM Client for Gemini / OpenAI with deterministic offline fallback."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

import httpx


def has_live_llm() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("OPENAI_API_KEY"))


def call_llm_with_tools(
    system_prompt: str,
    user_message: str,
    tools: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Call Gemini or OpenAI with function/tool schemas. Returns None if no API key is set."""
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        try:
            model = os.environ.get("ADK_MODEL", "gemini-3.8-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            fn_decls = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                }
                for t in tools
            ]
            body = {
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_message}]}],
                "tools": [{"functionDeclarations": fn_decls}],
            }
            resp = httpx.post(url, json=body, timeout=20.0)
            resp.raise_for_status()
            data = resp.json()
            parts = data["candidates"][0]["content"]["parts"]
            tool_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            text = "\n".join(p["text"] for p in parts if "text" in p).strip()
            return {"text": text, "tool_calls": tool_calls, "provider": "gemini"}
        except Exception:
            return None

    openai_key = os.environ.get("OPENAI_API_KEY")
    if openai_key:
        try:
            oai_tools = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["inputSchema"],
                    },
                }
                for t in tools
            ]
            body = {
                "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                "tools": oai_tools,
            }
            resp = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}"},
                json=body,
                timeout=20.0,
            )
            resp.raise_for_status()
            msg = resp.json()["choices"][0]["message"]
            tool_calls = []
            for tc in msg.get("tool_calls") or []:
                tool_calls.append(
                    {
                        "name": tc["function"]["name"],
                        "args": json.loads(tc["function"].get("arguments") or "{}"),
                    }
                )
            return {"text": msg.get("content") or "", "tool_calls": tool_calls, "provider": "openai"}
        except Exception:
            return None

    return None
