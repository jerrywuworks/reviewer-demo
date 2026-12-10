"""Claude provider: one chat call on the Anthropic Messages API, through the official SDK.

The reviewer's steps send OpenAI-style message lists and expect the reply text back as
one JSON object. This adapter keeps that contract: a leading system message becomes the
top-level system prompt, only text blocks are returned, and the JSON object is pulled out
of any surrounding prose or code fence.
"""

import sys

MAX_TOKENS = 16000  # room for a Fix reply, which is a whole source file
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _client():
    import anthropic  # imported here so the other providers work without the SDK installed

    # reads ANTHROPIC_API_KEY (or an `ant auth login` profile); the SDK retries 429s and 5xx
    return anthropic.Anthropic()


def claude_chat(model: str, messages: list[dict], client=None) -> str:
    """Return the reply text; "" when the model declines (callers treat it as a bad reply)."""
    client = client or _client()
    system = None
    if messages and messages[0]["role"] == "system":
        system, messages = messages[0]["content"], messages[1:]
    kw = {"model": model, "max_tokens": MAX_TOKENS, "messages": messages,
          # on a safety decline, the API re-runs the request on a fallback model
          "betas": [FALLBACK_BETA], "fallbacks": "default"}
    if system:
        kw["system"] = system
    resp = client.beta.messages.create(**kw)
    if resp.stop_reason == "refusal":
        d = resp.stop_details
        print(f"claude: {model} refused ({getattr(d, 'category', None)}); treating as no reply",
              file=sys.stderr)
        return ""
    text = "".join(b.text for b in resp.content if b.type == "text")
    return _json_object(text)


def _json_object(text: str) -> str:
    """The outermost {...} in text, or text unchanged if there is none."""
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if 0 <= start < end else text
