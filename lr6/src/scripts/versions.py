"""SDK versions and the Gemini models available to the key (models.list, no generate requests).

    uv run --project assistant python scripts/versions.py
"""

import os
import sys
from importlib.metadata import version

from google import genai
from svitlyna_ai import Limits
from svitlyna_assistant.cli import setup_env

sys.stdout.reconfigure(encoding="utf-8")
setup_env()
for package in ("google-genai", "mcp", "a2a-sdk", "httpx", "pydantic"):
    print(f"{package:<14}{version(package)}")
print(f"\nmodel in use (GEMINI_MODEL, default): {Limits().model}, thinking level {Limits().thinking_level}")
print("\nmodels with generateContent:")
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
for m in client.models.list():
    if "generateContent" in (m.supported_actions or []):
        print(f"  {m.name:<45} in {m.input_token_limit:>8} out {m.output_token_limit:>6}  {m.display_name}")
