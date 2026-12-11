"""Real-LLM smoke test — run manually, never collected by pytest.

    python tests/smoke_real_llm.py

Requires a live OpenAI-compatible endpoint and key:

    set LLM_BASE_URL=http://127.0.0.1:31415/v1
    set LLM_API_KEY=your-key
    set LLM_MODEL=auto

Honest reporting contract:
  * no key/endpoint configured  -> prints SKIPPED and exits 0 (never "passed")
  * round-trip succeeds         -> prints PASS with measured latency
  * round-trip fails            -> prints FAIL with the classified error
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.config import SettingsManager           # noqa: E402
from studio.core import Store                       # noqa: E402
from studio.llm_provider import LLMProviderManager  # noqa: E402
from studio.models import ProviderSettings          # noqa: E402


def main() -> int:
    endpoint = os.getenv('LLM_BASE_URL', 'http://127.0.0.1:31415/v1')
    model = os.getenv('LLM_MODEL', 'auto')
    key = os.getenv('LLM_API_KEY', '')

    if not key:
        print('SKIPPED: LLM_API_KEY is not configured.')
        print('This smoke test never reports PASS without a real round-trip.')
        return 0

    # Isolated throwaway store: the smoke test never touches studio data.
    store = Store(Path(tempfile.gettempdir()) / 'nx-llm-smoke.sqlite3')
    manager = LLMProviderManager(store, settings=SettingsManager(store))
    candidate = ProviderSettings(endpoint=endpoint, model=model,
                                 timeout=30.0, max_retries=1)
    result = manager.test_with(candidate, key)

    if result.get('connected'):
        print(f"PASS: real LLM round-trip | endpoint={endpoint} | model={model} "
              f"| latency={result.get('latency_ms')}ms")
        return 0

    print(f"FAIL: kind={result.get('kind')} | {result.get('message', '')[:300]}")
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
