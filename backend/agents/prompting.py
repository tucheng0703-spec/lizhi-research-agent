from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from backend.schemas.agent import EvidenceItem, ResearchIntent, ResearchMemory


class PromptConfigurationError(RuntimeError):
    """Raised at startup when the production prompt contract is incomplete."""


@dataclass(frozen=True, slots=True)
class ComposedPrompt:
    prompt_id: str
    version: str
    intent_prompt_id: str
    prompt_hash: str
    system_text: str
    user_text: str


class PromptRegistry:
    """Load immutable prompt files and compose a reproducible run contract."""

    def __init__(self, prompt_dir: Path | None = None) -> None:
        self.prompt_dir = prompt_dir or Path(__file__).parents[1] / "prompts"
        manifest_path = self.prompt_dir / "manifest.json"
        try:
            self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PromptConfigurationError(
                f"Prompt manifest 无法读取：{manifest_path}"
            ) from exc
        self._validate_manifest()

    def _validate_manifest(self) -> None:
        required = {
            "prompt_id", "version", "base", "schema", "intents",
            "query_expansion",
        }
        missing = required - set(self.manifest)
        if missing:
            raise PromptConfigurationError(
                f"Prompt manifest 缺少字段：{sorted(missing)}"
            )
        intent_files = self.manifest.get("intents") or {}
        for intent in ResearchIntent:
            if intent.value not in intent_files:
                raise PromptConfigurationError(
                    f"Prompt manifest 缺少意图模板：{intent.value}"
                )
        for relative in [
            self.manifest["base"],
            self.manifest["schema"],
            self.manifest["query_expansion"],
            *intent_files.values(),
        ]:
            path = self.prompt_dir / relative
            if not path.is_file():
                raise PromptConfigurationError(f"Prompt 文件不存在：{path}")

    def compose(
        self,
        *,
        intent: ResearchIntent,
        question: str,
        memory: ResearchMemory,
        evidence: list[EvidenceItem],
    ) -> ComposedPrompt:
        intent_file = self.manifest["intents"][intent.value]
        base = self._read(self.manifest["base"])
        intent_text = self._read(intent_file)
        schema_text = self._read(self.manifest["schema"])
        system_text = "\n\n".join(
            [base, f"## 当前意图约束\n{intent_text}", f"## 输出契约\n{schema_text}"]
        )
        evidence_package = [
            {
                "evidence_id": index,
                "document_id": item.document_id,
                "title": item.title,
                "authors": item.authors,
                "year": item.year,
                "doi": item.doi,
                "page": item.page_number,
                "quote": item.quote,
                "source_type": item.source_type,
                "retrieval_reason": item.retrieval_reason,
                "retrieval_round": item.retrieval_round,
                "relevance_score": item.score,
            }
            for index, item in enumerate(evidence, start=1)
        ]
        memory_package = {
            "current_topic": memory.current_topic,
            "research_goal": memory.research_goal,
            "entities": memory.entities,
            "constraints": memory.constraints,
            "key_document_ids": memory.key_document_ids,
        }
        user_text = json.dumps(
            {
                "original_query": question,
                "memory_for_reference_resolution_only": memory_package,
                "evidence_package": evidence_package,
            },
            ensure_ascii=False,
        )
        digest = hashlib.sha256(
            (system_text + "\n" + user_text).encode("utf-8")
        ).hexdigest()
        return ComposedPrompt(
            prompt_id=self.manifest["prompt_id"],
            version=self.manifest["version"],
            intent_prompt_id=Path(intent_file).stem,
            prompt_hash=digest,
            system_text=system_text,
            user_text=user_text,
        )

    def _read(self, relative: str) -> str:
        return (self.prompt_dir / relative).read_text(encoding="utf-8").strip()

    def query_expansion_prompt(self) -> tuple[str, str, str]:
        relative = self.manifest["query_expansion"]
        return (
            Path(relative).stem,
            self.manifest["version"],
            self._read(relative),
        )
