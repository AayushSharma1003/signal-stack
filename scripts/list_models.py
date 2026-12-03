"""Show which chat models your API keys can use, and which ones Signal Stack will pick.

  python -m scripts.list_models
Copy the picks into .env (GROQ_MODEL, GROQ_FAST_MODEL, GEMINI_MODEL, GEMINI_FAST_MODEL) to pin them.
"""
from signalstack.llm import _providers, list_models, resolve_model


def main() -> None:
    providers = _providers()
    if not providers:
        raise SystemExit("No API keys found in .env")
    for p in providers:
        print(f"\n== {p.name} ==")
        try:
            models = list_models(p)
        except Exception as exc:
            print("  could not list models:", exc)
            continue
        for m in models:
            print("  ", m)
        print(f"  -> main pick: {resolve_model(p, fast=False)}")
        print(f"  -> fast pick: {resolve_model(p, fast=True)}")


if __name__ == "__main__":
    main()
