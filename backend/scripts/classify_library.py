from __future__ import annotations

import argparse
import json

from backend.config.settings import Settings
from backend.repositories.classification_repository import (
    ClassificationRepository,
)
from backend.repositories.document_repository import DocumentRepository
from backend.services.classification_service import ClassificationService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="为本地科研文献批量生成中英文统一分类数据。",
    )
    parser.add_argument(
        "--space-id",
        help="只处理指定研究空间；不传时处理全部研究空间。",
    )
    parser.add_argument(
        "--version",
        default="taxonomy-v1.0.0",
        help="分类版本标识，默认 taxonomy-v1.0.0。",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    settings = Settings.from_env()
    repository = ClassificationRepository(settings.database_path)
    service = ClassificationService(repository)

    if args.space_id:
        space_ids = [args.space_id]
    else:
        spaces = DocumentRepository(settings.database_path).list_spaces()
        space_ids = [space.id for space in spaces]

    if not space_ids:
        print("没有可分类的研究空间。")
        return 0

    results = [
        service.rebuild(space_id, args.version).model_dump(mode="json")
        for space_id in space_ids
    ]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
