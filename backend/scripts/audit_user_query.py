from __future__ import annotations

import argparse

from backend.config.settings import Settings
from backend.repositories.agent_repository import AgentRepository


def main() -> int:
    parser = argparse.ArgumentParser(
        description="只读检查用户 Query 的文献定位与逐页精读结果。",
    )
    parser.add_argument("--query", required=True)
    parser.add_argument("--space-id", required=True)
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()

    settings = Settings.from_env()
    repository = AgentRepository(settings.database_path)
    candidates = repository.locate_documents(
        args.query,
        space_id=args.space_id,
        limit=args.limit,
    )
    print(f"候选文献：{len(candidates)}")
    for index, item in enumerate(candidates, start=1):
        path = " → ".join(item.taxonomy_path_zh)
        print(
            f"{index}. {item.title}\n"
            f"   score={item.score} path={path}\n"
            f"   matched={', '.join(item.matched_terms)}"
        )
    evidence = repository.deep_read_documents(
        args.query,
        [item.document_id for item in candidates],
        limit=args.limit,
    )
    print(f"\n精读证据页：{len(evidence)}")
    for index, item in enumerate(evidence, start=1):
        quote = " ".join(item.quote.split())
        print(
            f"{index}. {item.title} · p.{item.page_number} "
            f"· score={item.score}\n   {quote[:220]}"
        )
    return 0 if candidates and evidence else 2


if __name__ == "__main__":
    raise SystemExit(main())
