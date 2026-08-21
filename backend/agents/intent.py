from __future__ import annotations

import re
from dataclasses import dataclass

from backend.schemas.agent import IntentTransition, ResearchIntent
from backend.schemas.agent import ResearchMemory


@dataclass(slots=True)
class IntentDecision:
    intent: ResearchIntent
    confidence: float
    triggers: list[str]
    secondary_intent: ResearchIntent | None
    slots: dict[str, str]
    missing_slots: list[str]


@dataclass(slots=True)
class SessionContext:
    session_id: str
    active_intent: ResearchIntent | None
    slots: dict[str, str]
    memory: ResearchMemory


@dataclass(slots=True)
class TransitionDecision:
    transition: IntentTransition
    previous_intent: ResearchIntent | None
    reason: str


class IntentRecognizer:
    _intent_patterns = {
        ResearchIntent.RELATION_ANALYSIS: (
            "这几篇论文",
            "这几篇文献",
            "这些论文",
            "这些文献",
            "论文之间的关联",
            "文献之间的关联",
            "论文之间的关系",
            "文献之间的关系",
            "跨文献",
            "共同结论",
            "整合分析",
            "综合这些论文",
            "relationship between these papers",
            "cross-paper synthesis",
        ),
        ResearchIntent.COMPARISON: (
            "比较",
            "对比",
            "区别",
            "差异",
            "优于",
            "versus",
            " vs ",
            "difference",
            "compare",
        ),
        ResearchIntent.RESEARCH_GAP: (
            "研究空白",
            "不足",
            "局限",
            "未来研究",
            "展望",
            "research gap",
            "limitation",
            "future research",
        ),
        ResearchIntent.METHOD_REVIEW: (
            "研究方法",
            "如何测量",
            "变量",
            "数据集",
            "样本",
            "模型",
            "实证方法",
            "method",
            "measure",
            "dataset",
        ),
        ResearchIntent.DOCUMENT_SPECIFIC: (
            "这篇论文",
            "该论文",
            "这篇文章",
            "指定论文",
            "全文",
            "this paper",
            "this article",
        ),
        ResearchIntent.EVIDENCE_LOOKUP: (
            "哪篇论文",
            "哪一篇论文",
            "哪篇文献",
            "哪一篇文献",
            "那一篇文献",
            "哪个文献",
            "原文",
            "页码",
            "出处",
            "证据",
            "引用",
            "evidence",
            "citation",
            "source",
        ),
        ResearchIntent.MECHANISM_ANALYSIS: (
            "如何影响",
            "为什么",
            "作用机制",
            "如何帮助",
            "如何降低",
            "如何提高",
            "如何改变",
            "怎么改变",
            "作用",
            "影响",
            "机制",
            "分析",
            "探讨",
            "how",
            "why",
            "effect",
            "impact",
        ),
    }

    _required_slots = {
        ResearchIntent.COMPARISON: {"comparison_a", "comparison_b"},
        ResearchIntent.DOCUMENT_SPECIFIC: {"document_title"},
    }

    def recognize(
        self, question: str, inherited_slots: dict[str, str] | None = None
    ) -> IntentDecision:
        normalized = f" {question.lower().strip()} "
        scores: list[tuple[int, ResearchIntent, list[str]]] = []
        for intent, patterns in self._intent_patterns.items():
            triggers = [pattern for pattern in patterns if pattern in normalized]
            scores.append((len(triggers), intent, triggers))
        scores.sort(key=lambda item: item[0], reverse=True)
        best_score, intent, triggers = scores[0]
        secondary = (
            scores[1][1]
            if scores[1][0] > 0 and scores[1][0] == best_score
            else None
        )
        if best_score == 0:
            intent = ResearchIntent.EVIDENCE_LOOKUP
            confidence = 0.55
        else:
            confidence = min(0.98, 0.68 + best_score * 0.1)
        slots = dict(inherited_slots or {})
        extracted = self._extract_slots(question, intent)
        if (
            slots.get("topic")
            and len(question.strip()) < 40
            and any(
                marker in question
                for marker in ("那", "它", "具体", "进一步", "这种", "这些")
            )
        ):
            extracted["focus"] = extracted.pop("topic")
        slots.update(extracted)
        required = self._required_slots.get(intent, set())
        missing = sorted(slot for slot in required if not slots.get(slot))
        return IntentDecision(
            intent=intent,
            confidence=confidence,
            triggers=triggers,
            secondary_intent=secondary,
            slots=slots,
            missing_slots=missing,
        )

    def resume_pending(
        self,
        answer: str,
        *,
        intent: ResearchIntent,
        slots: dict[str, str],
        missing_slots: list[str],
    ) -> IntentDecision:
        """Fill the exact slots requested by a persisted PendingTask."""
        merged = dict(slots)
        value = answer.strip(" \t\r\n？?。；;")
        missing = list(missing_slots)
        if {"comparison_a", "comparison_b"}.issubset(set(missing)):
            pair = re.split(
                r"\s*(?:与|和|跟|对比|比较|vs\.?|versus|、|,|，)\s*",
                value,
                maxsplit=1,
                flags=re.IGNORECASE,
            )
            if len(pair) == 2 and all(item.strip() for item in pair):
                merged["comparison_a"] = pair[0].strip("《》“”\"")
                merged["comparison_b"] = pair[1].strip("《》“”\"")
        elif len(missing) == 1 and value:
            merged[missing[0]] = value.strip("《》“”\"")
        else:
            for slot in list(missing):
                match = re.search(
                    rf"{re.escape(slot)}\s*[:：=]\s*([^；;，,]+)",
                    value,
                    re.IGNORECASE,
                )
                if match:
                    merged[slot] = match.group(1).strip()
        remaining = [slot for slot in missing if not merged.get(slot)]
        return IntentDecision(
            intent=intent,
            confidence=0.98 if not remaining else 0.82,
            triggers=["pending_task_resume"],
            secondary_intent=None,
            slots=merged,
            missing_slots=remaining,
        )

    @staticmethod
    def is_explicit_switch(question: str) -> bool:
        return any(
            phrase in question
            for phrase in (
                "换一个问题",
                "换个问题",
                "取消",
                "不用了",
                "重新开始",
                "新问题",
            )
        )

    def detect_transition(
        self,
        question: str,
        decision: IntentDecision,
        context: SessionContext,
    ) -> TransitionDecision:
        previous = context.active_intent
        if previous is None:
            return TransitionDecision(
                IntentTransition.START, None, "会话首轮"
            )
        explicit_switch = any(
            phrase in question
            for phrase in (
                "换一个问题",
                "改为",
                "不要这个",
                "再比较",
                "换成",
                "另一个",
            )
        )
        if decision.intent != previous:
            return TransitionDecision(
                IntentTransition.SWITCH,
                previous,
                (
                    "检测到显式切换词且意图变化"
                    if explicit_switch
                    else "当前意图与上一轮不同"
                ),
            )
        changed_slots = {
            key
            for key, value in decision.slots.items()
            if value and context.slots.get(key) not in {None, value}
        }
        if changed_slots:
            return TransitionDecision(
                IntentTransition.REFINE,
                previous,
                f"同一意图下更新词槽：{', '.join(sorted(changed_slots))}",
            )
        return TransitionDecision(
            IntentTransition.CONTINUE, previous, "延续上一轮意图与词槽"
        )

    @staticmethod
    def _extract_slots(
        question: str, intent: ResearchIntent
    ) -> dict[str, str]:
        slots: dict[str, str] = {"topic": question.strip(" ？?。")}
        focus_match = re.search(
            r"(?:我想知道)?(?:我的)?(.{2,60}?)(?:是|在)?"
            r"(?:哪一篇|那一篇|哪个|哪|那)(?:篇)?(?:文献|论文|文章)",
            question,
        )
        if focus_match:
            focus = focus_match.group(1).strip(" ，,：:的")
            if focus:
                slots["focus"] = focus
        title_match = re.search(r"[《“\"]([^》”\"]{4,200})[》”\"]", question)
        if title_match:
            slots["document_title"] = title_match.group(1).strip()
        year_match = re.search(
            r"((?:19|20)\d{2})(?:\s*[-到至]\s*((?:19|20)\d{2}))?",
            question,
        )
        if year_match:
            slots["time_scope"] = (
                year_match.group(1)
                if not year_match.group(2)
                else f"{year_match.group(1)}-{year_match.group(2)}"
            )
        comparison = re.search(
            r"(?:比较|对比)\s*(.+?)\s*(?:与|和|跟|vs\.?|versus)\s*(.+?)(?:的|在|有何|有什么|$)",
            question,
            re.IGNORECASE,
        )
        if comparison:
            slots["comparison_a"] = comparison.group(1).strip()
            slots["comparison_b"] = comparison.group(2).strip(" ？?。")
        mechanism = re.search(
            r"(.{2,80}?)(?:如何|怎么|怎样)(?:会)?(?:影响|帮助|降低|提高|改善|作用于)(.{2,80}?)(?:[？?。]|$)",
            question,
        )
        if mechanism:
            slots["factor"] = mechanism.group(1).strip()
            slots["outcome"] = mechanism.group(2).strip()
        method_terms = re.findall(
            r"双重差分|DID|结构方程|SEM|回归|实验|案例研究|网络分析|问卷",
            question,
            re.IGNORECASE,
        )
        if method_terms:
            slots["method"] = " ".join(dict.fromkeys(method_terms))
        population_terms = re.findall(
            r"慢性病患者|癌症患者|医生|患者|用户|团队|大学生|研究生",
            question,
        )
        if population_terms:
            slots["population"] = " ".join(dict.fromkeys(population_terms))
        if intent == ResearchIntent.DOCUMENT_SPECIFIC and not slots.get(
            "document_title"
        ):
            vague = re.search(r"(?:关于|围绕)\s*(.+?)(?:这篇|论文)", question)
            if vague:
                slots["document_title"] = vague.group(1).strip()
        return slots
