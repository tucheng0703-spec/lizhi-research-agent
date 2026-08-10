from __future__ import annotations

import argparse
import sqlite3

from backend.config.settings import Settings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="抽查双语分类的分布与叶子分类样本。",
    )
    parser.add_argument("--space-id", required=True)
    parser.add_argument("--leaf-code")
    parser.add_argument("--limit", type=int, default=40)
    args = parser.parse_args()

    settings = Settings.from_env()
    connection = sqlite3.connect(settings.database_path)
    connection.row_factory = sqlite3.Row
    version = connection.execute(
        """
        SELECT id, version_key
        FROM taxonomy_versions
        WHERE space_id = ? AND status = 'published'
        ORDER BY published_at DESC LIMIT 1
        """,
        (args.space_id,),
    ).fetchone()
    if version is None:
        print("该研究空间没有已发布分类。")
        return 1

    if args.leaf_code:
        rows = connection.execute(
            """
            SELECT d.language, d.title, a.confidence, a.evidence_json
            FROM document_taxonomy_assignments a
            JOIN taxonomy_nodes n ON n.id = a.node_id
            JOIN documents d ON d.id = a.document_id
            WHERE a.version_id = ? AND a.level = 3 AND n.code = ?
            ORDER BY d.language, d.title
            LIMIT ?
            """,
            (version["id"], args.leaf_code, args.limit),
        ).fetchall()
        print(f"version={version['version_key']} leaf={args.leaf_code}")
        for row in rows:
            print(
                f"{row['language'] or 'unknown'} | "
                f"{row['confidence']:.3f} | {row['title']}"
            )
        return 0

    rows = connection.execute(
        """
        SELECT n.code, n.name_zh, n.name_en, COUNT(*) AS document_count,
               SUM(CASE WHEN d.language = 'zh' THEN 1 ELSE 0 END) AS zh_count,
               SUM(CASE WHEN d.language = 'en' THEN 1 ELSE 0 END) AS en_count,
               ROUND(AVG(a.confidence), 3) AS average_confidence
        FROM document_taxonomy_assignments a
        JOIN taxonomy_nodes n ON n.id = a.node_id
        JOIN documents d ON d.id = a.document_id
        WHERE a.version_id = ? AND a.level = 3
        GROUP BY n.id
        ORDER BY document_count DESC, n.code
        """,
        (version["id"],),
    ).fetchall()
    print(f"version={version['version_key']}")
    for row in rows:
        print(
            f"{row['code']} | {row['document_count']} | "
            f"zh={row['zh_count']} en={row['en_count']} | "
            f"confidence={row['average_confidence']:.3f} | "
            f"{row['name_zh']} / {row['name_en']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
