from __future__ import annotations

import html
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from backend.repositories.classification_repository import (
    ClassificationRepository,
)
from backend.schemas.classification import (
    ClassifiedDocumentItem,
    ClassificationRebuildResult,
    DocumentClassificationView,
    TaxonomyNodeView,
    TaxonomyTreeView,
)


CLASSIFIER_VERSION = "bilingual-hierarchical-rules-v1.0.0"


@dataclass(frozen=True, slots=True)
class NodeSpec:
    code: str
    parent_code: str | None
    level: int
    name_zh: str
    name_en: str
    keywords_zh: tuple[str, ...] = ()
    keywords_en: tuple[str, ...] = ()
    fallback: bool = False


NODES: tuple[NodeSpec, ...] = (
    NodeSpec(
        "H", None, 1, "医疗健康与在线医疗", "Healthcare & Online Health",
        ("医疗", "医生", "患者", "健康", "医院", "医护", "诊疗"),
        ("healthcare", "medical", "physician", "doctor", "patient", "hospital", "health"),
    ),
    NodeSpec(
        "D", None, 1, "数字平台与信息系统", "Digital Platforms & Information Systems",
        ("数字平台", "在线平台", "互联网平台", "信息系统", "平台治理", "数字劳动"),
        ("digital platform", "online platform", "information systems", "platform governance", "digital labor"),
    ),
    NodeSpec(
        "M", None, 1, "营销与消费者行为", "Marketing & Consumer Behavior",
        ("消费者", "购买", "营销", "品牌", "价格", "促销", "满意", "忠诚"),
        ("consumer", "purchase", "marketing", "brand", "price", "discount", "satisfaction", "loyalty"),
    ),
    NodeSpec(
        "A", None, 1, "人工智能、数据与工程", "AI, Data & Engineering",
        ("人工智能", "机器学习", "深度学习", "数据分析", "信号", "控制系统", "工程"),
        ("artificial intelligence", "machine learning", "deep learning", "classification", "signal", "smart systems", "engineering"),
    ),
    NodeSpec(
        "N", None, 1, "网络、扩散与复杂系统", "Networks, Diffusion & Complex Systems",
        ("复杂网络", "网络结构", "扩散", "传播", "鲁棒性", "脆弱性", "中心性"),
        ("complex network", "network structure", "diffusion", "spreading", "robustness", "fragility", "centrality"),
    ),
    NodeSpec(
        "R", None, 1, "研究方法与其他主题", "Research Methods & Other Topics",
        fallback=True,
    ),
    NodeSpec(
        "H-ONLINE", "H", 2, "在线医疗平台与社区", "Online Healthcare Platforms & Communities",
        ("在线医疗", "在线健康", "互联网医疗", "医疗平台", "健康社区", "在线问诊"),
        ("online healthcare", "online health", "health platform", "medical platform", "online consultation", "health community"),
    ),
    NodeSpec(
        "H-MGMT", "H", 2, "医疗管理、资源与公平", "Healthcare Management, Resources & Equity",
        ("医疗资源", "健康公平", "医联体", "分级诊疗", "医疗管理", "机会不平等"),
        ("health equity", "health inequality", "healthcare resources", "integrated care", "healthcare management", "resource allocation"),
    ),
    NodeSpec(
        "H-SMART", "H", 2, "智慧医疗与健康数据", "Smart Healthcare & Health Data",
        ("智慧医疗", "医疗大数据", "健康大数据", "智能医疗", "知识服务"),
        ("smart healthcare", "health data", "medical data", "intelligent healthcare", "knowledge service"),
    ),
    NodeSpec(
        "H-GENERAL", "H", 2, "其他医疗健康研究", "Other Healthcare Research",
        fallback=True,
    ),
    NodeSpec(
        "D-PLATFORM", "D", 2, "平台治理与商业模式", "Platform Governance & Business Models",
        ("平台治理", "商业模式", "价值共创", "平台绩效", "平台参与"),
        ("platform governance", "business model", "value co-creation", "platform performance", "platform participation"),
    ),
    NodeSpec(
        "D-COMMUNITY", "D", 2, "在线社区与社交媒体", "Online Communities & Social Media",
        ("在线社区", "社交媒体", "知识共享", "虚假信息", "在线评论", "用户贡献"),
        ("online community", "social media", "knowledge sharing", "misinformation", "online review", "user contribution"),
    ),
    NodeSpec(
        "D-GENERAL", "D", 2, "其他数字平台研究", "Other Digital Platform Research",
        fallback=True,
    ),
    NodeSpec(
        "M-BEHAVIOR", "M", 2, "消费者决策与关系", "Consumer Decisions & Relationships",
        ("消费者决策", "购买行为", "采纳", "持续使用", "满意度", "忠诚"),
        ("consumer decision", "purchase behavior", "adoption", "continuous use", "satisfaction", "loyalty"),
    ),
    NodeSpec(
        "M-STRATEGY", "M", 2, "营销策略与市场沟通", "Marketing Strategy & Communication",
        ("营销策略", "品牌沟通", "口碑", "价格折扣", "促销", "广告"),
        ("marketing strategy", "brand communication", "word-of-mouth", "price discount", "promotion", "advertising"),
    ),
    NodeSpec(
        "M-GENERAL", "M", 2, "其他营销研究", "Other Marketing Research",
        fallback=True,
    ),
    NodeSpec(
        "A-ML", "A", 2, "机器学习与数据分析", "Machine Learning & Data Analytics",
        ("机器学习", "深度学习", "分类方法", "特征选择", "数据挖掘", "预测"),
        ("machine learning", "deep learning", "classification", "feature selection", "data mining", "prediction"),
    ),
    NodeSpec(
        "A-ENGINEERING", "A", 2, "信号、系统与工程应用", "Signals, Systems & Engineering Applications",
        ("信号处理", "控制系统", "智能系统", "工程应用", "电路", "传感器"),
        ("signal processing", "control system", "smart system", "engineering application", "circuit", "sensor"),
    ),
    NodeSpec(
        "A-GENERAL", "A", 2, "其他人工智能与工程研究", "Other AI & Engineering Research",
        fallback=True,
    ),
    NodeSpec(
        "N-DIFFUSION", "N", 2, "网络扩散与传播", "Network Diffusion & Spreading",
        ("扩散", "传播", "级联", "社会强化"),
        ("diffusion", "spreading", "cascade", "social reinforcement"),
    ),
    NodeSpec(
        "N-STRUCTURE", "N", 2, "网络结构与韧性", "Network Structure & Resilience",
        ("网络结构", "中心性", "鲁棒性", "脆弱性", "网络韧性"),
        ("network structure", "centrality", "robustness", "fragility", "resilience"),
    ),
    NodeSpec(
        "N-GENERAL", "N", 2, "其他复杂系统研究", "Other Complex Systems Research",
        fallback=True,
    ),
    NodeSpec(
        "R-METHOD", "R", 2, "实证方法与研究设计", "Empirical Methods & Research Design",
        ("准实验", "结构方程", "案例研究", "实证研究", "量表开发", "fsqca"),
        ("quasi-experiment", "structural equation", "case study", "empirical study", "scale development", "fsqca"),
    ),
    NodeSpec(
        "R-OTHER", "R", 2, "其他与待确认", "Other & To Be Reviewed",
        fallback=True,
    ),
    NodeSpec(
        "H-ONLINE-TEAM", "H-ONLINE", 3, "医生团队与协作", "Physician Teams & Collaboration",
        ("医生团队", "医疗团队", "团队构建", "团队加入", "团队多样性", "医生协作"),
        ("physician team", "medical team", "team joining", "team diversity", "physician collaboration"),
    ),
    NodeSpec(
        "H-ONLINE-PATIENT", "H-ONLINE", 3, "患者选择与平台使用", "Patient Choice & Platform Use",
        ("患者选择", "择医", "问诊选择", "平台使用", "持续使用", "患者行为"),
        ("patient choice", "selecting physicians", "consultation choice", "platform use", "continuous use", "patient behavior"),
    ),
    NodeSpec(
        "H-ONLINE-SERVICE", "H-ONLINE", 3, "医生服务与绩效", "Physician Services & Performance",
        ("医生服务", "服务绩效", "在线绩效", "服务评价", "咨询服务", "医生行为"),
        ("physician service", "service performance", "online performance", "service evaluation", "consultation service", "physician behavior"),
    ),
    NodeSpec(
        "H-ONLINE-INFO", "H-ONLINE", 3, "健康信息与在线互动", "Health Information & Online Interaction",
        ("健康信息", "信息支持", "情感支持", "知识共享", "医患互动", "虚假健康信息"),
        ("health information", "informational support", "emotional support", "knowledge sharing", "patient-physician interaction", "health misinformation"),
    ),
    NodeSpec(
        "H-ONLINE-GENERAL", "H-ONLINE", 3, "在线医疗综合研究", "General Online Healthcare Research",
        fallback=True,
    ),
    NodeSpec(
        "H-MGMT-EQUITY", "H-MGMT", 3, "医疗资源配置与健康公平", "Healthcare Resources & Health Equity",
        ("资源配置", "健康公平", "健康不公平", "机会不平等", "医疗差异"),
        ("resource allocation", "health equity", "health inequality", "health disparities", "unequal access"),
    ),
    NodeSpec(
        "H-MGMT-DELIVERY", "H-MGMT", 3, "诊疗服务与组织协同", "Care Delivery & Organizational Coordination",
        ("医联体", "分级诊疗", "诊疗模式", "协调契约", "医疗服务模式"),
        ("integrated care", "hierarchical diagnosis", "care delivery", "coordination contract", "health service model"),
    ),
    NodeSpec(
        "H-MGMT-GENERAL", "H-MGMT", 3, "医疗管理综合研究", "General Healthcare Management Research",
        fallback=True,
    ),
    NodeSpec(
        "H-SMART-DATA", "H-SMART", 3, "医疗健康数据与知识服务", "Health Data & Knowledge Services",
        ("医疗大数据", "健康大数据", "知识发现", "知识服务", "健康数据"),
        ("medical big data", "health big data", "knowledge discovery", "knowledge service", "health data"),
    ),
    NodeSpec(
        "H-SMART-INTELLIGENCE", "H-SMART", 3, "智能协同医疗", "Intelligent Collaborative Healthcare",
        ("智能医疗", "智慧医疗", "智能协同", "医联网"),
        ("intelligent healthcare", "smart healthcare", "intelligent collaboration", "healthcare internet"),
    ),
    NodeSpec(
        "H-SMART-GENERAL", "H-SMART", 3, "智慧医疗综合研究", "General Smart Healthcare Research",
        fallback=True,
    ),
    NodeSpec(
        "H-GENERAL-CARE", "H-GENERAL", 3, "医疗健康综合主题", "General Healthcare Topics",
        fallback=True,
    ),
    NodeSpec(
        "D-PLATFORM-VALUE", "D-PLATFORM", 3, "价值共创与商业价值", "Value Co-creation & Business Value",
        ("价值共创", "商业价值", "价值实现", "共享平台"),
        ("value co-creation", "business value", "value realization", "sharing platform"),
    ),
    NodeSpec(
        "D-PLATFORM-PERFORMANCE", "D-PLATFORM", 3, "平台参与、治理与绩效", "Platform Participation, Governance & Performance",
        ("平台参与", "平台治理", "平台绩效", "平台行为", "平台竞争"),
        ("platform participation", "platform governance", "platform performance", "platform behavior", "platform competition"),
    ),
    NodeSpec(
        "D-PLATFORM-GENERAL", "D-PLATFORM", 3, "数字平台综合研究", "General Digital Platform Research",
        fallback=True,
    ),
    NodeSpec(
        "D-COMMUNITY-KNOWLEDGE", "D-COMMUNITY", 3, "知识共享与社会影响", "Knowledge Sharing & Social Influence",
        ("知识共享", "知识协作", "社会影响", "用户贡献", "同侪反馈"),
        ("knowledge sharing", "knowledge collaboration", "social influence", "user contribution", "peer feedback"),
    ),
    NodeSpec(
        "D-COMMUNITY-CONTENT", "D-COMMUNITY", 3, "在线内容、评论与虚假信息", "Online Content, Reviews & Misinformation",
        ("在线内容", "在线评论", "虚假信息", "口碑", "文本评论"),
        ("online content", "online review", "misinformation", "word-of-mouth", "textual review"),
    ),
    NodeSpec(
        "D-COMMUNITY-GENERAL", "D-COMMUNITY", 3, "在线社区综合研究", "General Online Community Research",
        fallback=True,
    ),
    NodeSpec(
        "D-GENERAL-PLATFORM", "D-GENERAL", 3, "数字平台其他主题", "Other Digital Platform Topics",
        fallback=True,
    ),
    NodeSpec(
        "M-BEHAVIOR-ADOPTION", "M-BEHAVIOR", 3, "购买、采纳与使用决策", "Purchase, Adoption & Usage Decisions",
        ("购买", "采纳", "选择行为", "使用意愿", "购买意愿"),
        ("purchase", "adoption", "choice behavior", "usage intention", "purchase intention"),
    ),
    NodeSpec(
        "M-BEHAVIOR-RELATIONSHIP", "M-BEHAVIOR", 3, "满意、忠诚与持续关系", "Satisfaction, Loyalty & Continuance",
        ("满意", "忠诚", "持续使用", "感恩", "服务评价"),
        ("satisfaction", "loyalty", "continuance", "gratitude", "service evaluation"),
    ),
    NodeSpec(
        "M-BEHAVIOR-GENERAL", "M-BEHAVIOR", 3, "消费者行为综合研究", "General Consumer Behavior Research",
        fallback=True,
    ),
    NodeSpec(
        "M-STRATEGY-PRICE", "M-STRATEGY", 3, "价格、促销与销售", "Pricing, Promotion & Sales",
        ("价格", "折扣", "促销", "销售", "付费"),
        ("price", "discount", "promotion", "sales", "payment"),
    ),
    NodeSpec(
        "M-STRATEGY-BRAND", "M-STRATEGY", 3, "品牌、沟通与口碑", "Brand, Communication & Word-of-Mouth",
        ("品牌", "沟通", "口碑", "广告", "诚意"),
        ("brand", "communication", "word-of-mouth", "advertising", "sincerity"),
    ),
    NodeSpec(
        "M-STRATEGY-GENERAL", "M-STRATEGY", 3, "营销策略综合研究", "General Marketing Strategy Research",
        fallback=True,
    ),
    NodeSpec(
        "M-GENERAL-CONSUMER", "M-GENERAL", 3, "营销与消费者其他主题", "Other Marketing & Consumer Topics",
        fallback=True,
    ),
    NodeSpec(
        "A-ML-MODEL", "A-ML", 3, "建模、分类与预测", "Modeling, Classification & Prediction",
        ("模型", "分类", "预测", "特征选择", "决策方法"),
        ("model", "classification", "prediction", "feature selection", "decision method"),
    ),
    NodeSpec(
        "A-ML-TEXT", "A-ML", 3, "文本、情感与内容分析", "Text, Sentiment & Content Analytics",
        ("文本分析", "情感分析", "内容分析", "自然语言"),
        ("text analysis", "sentiment analysis", "content analysis", "natural language"),
    ),
    NodeSpec(
        "A-ML-GENERAL", "A-ML", 3, "数据分析综合研究", "General Data Analytics Research",
        fallback=True,
    ),
    NodeSpec(
        "A-ENGINEERING-SYSTEM", "A-ENGINEERING", 3, "智能系统与工程平台", "Smart Systems & Engineering Platforms",
        ("智能系统", "工程平台", "控制系统", "虚拟平台"),
        ("smart system", "engineering platform", "control system", "virtual platform"),
    ),
    NodeSpec(
        "A-ENGINEERING-SIGNAL", "A-ENGINEERING", 3, "信号、电路与感知", "Signals, Circuits & Sensing",
        ("信号", "电路", "传感", "模拟", "混合信号"),
        ("signal", "circuit", "sensing", "analog", "mixed signal"),
    ),
    NodeSpec(
        "A-ENGINEERING-GENERAL", "A-ENGINEERING", 3, "工程应用综合研究", "General Engineering Applications",
        fallback=True,
    ),
    NodeSpec(
        "A-GENERAL-TECH", "A-GENERAL", 3, "人工智能与工程其他主题", "Other AI & Engineering Topics",
        fallback=True,
    ),
    NodeSpec(
        "N-DIFFUSION-SPREAD", "N-DIFFUSION", 3, "信息与行为扩散", "Information & Behavioral Diffusion",
        ("信息扩散", "行为扩散", "传播过程", "社会强化"),
        ("information diffusion", "behavioral diffusion", "spreading process", "social reinforcement"),
    ),
    NodeSpec(
        "N-DIFFUSION-GENERAL", "N-DIFFUSION", 3, "扩散与传播综合研究", "General Diffusion & Spreading Research",
        fallback=True,
    ),
    NodeSpec(
        "N-STRUCTURE-ROBUST", "N-STRUCTURE", 3, "结构、中心性与韧性", "Structure, Centrality & Resilience",
        ("网络结构", "中心性", "鲁棒性", "脆弱性", "节点支配"),
        ("network structure", "centrality", "robustness", "fragility", "node dominance"),
    ),
    NodeSpec(
        "N-STRUCTURE-GENERAL", "N-STRUCTURE", 3, "网络结构综合研究", "General Network Structure Research",
        fallback=True,
    ),
    NodeSpec(
        "N-GENERAL-SYSTEM", "N-GENERAL", 3, "复杂系统其他主题", "Other Complex Systems Topics",
        fallback=True,
    ),
    NodeSpec(
        "R-METHOD-CAUSAL", "R-METHOD", 3, "因果识别与准实验", "Causal Inference & Quasi-experiments",
        ("准实验", "自然实验", "双重差分", "因果识别"),
        ("quasi-experiment", "natural experiment", "difference-in-differences", "causal inference"),
    ),
    NodeSpec(
        "R-METHOD-MIXED", "R-METHOD", 3, "结构方程、组态与混合方法", "SEM, Configurational & Mixed Methods",
        ("结构方程", "fsqca", "组态", "混合方法", "量表"),
        ("structural equation", "fsqca", "configurational", "mixed methods", "scale"),
    ),
    NodeSpec(
        "R-METHOD-GENERAL", "R-METHOD", 3, "实证方法综合研究", "General Empirical Methods",
        fallback=True,
    ),
    NodeSpec(
        "R-OTHER-REVIEW", "R-OTHER", 3, "待确认与其他主题", "To Be Reviewed & Other Topics",
        fallback=True,
    ),
)


class ClassificationService:
    def __init__(self, repository: ClassificationRepository) -> None:
        self.repository = repository
        self.by_code = {node.code: node for node in NODES}
        self.children: dict[str | None, list[NodeSpec]] = {}
        for node in NODES:
            self.children.setdefault(node.parent_code, []).append(node)

    def rebuild(
        self, space_id: str, version_key: str = "taxonomy-v1.0.0"
    ) -> ClassificationRebuildResult:
        documents = self.repository.list_documents_for_space(space_id)
        assignments: list[dict[str, Any]] = []
        languages: Counter[str] = Counter()
        leaves: Counter[str] = Counter()
        low_confidence = 0
        for document in documents:
            assignment = self._classify_document(document)
            assignments.append(assignment)
            languages[document.get("language") or "unknown"] += 1
            leaf_code = assignment["path_codes"][-1]
            leaf = self.by_code[leaf_code]
            leaves[f"{leaf.code}|{leaf.name_zh}|{leaf.name_en}"] += 1
            if assignment["confidence"] < 0.62:
                low_confidence += 1
        version_id, run_id, completed_at = self.repository.replace_taxonomy(
            space_id=space_id,
            version_key=version_key,
            classifier_version=CLASSIFIER_VERSION,
            nodes=self._node_rows(),
            assignments=assignments,
            language_counts=dict(languages),
            leaf_counts=dict(leaves),
            low_confidence_documents=low_confidence,
        )
        return ClassificationRebuildResult(
            run_id=run_id,
            space_id=space_id,
            version_id=version_id,
            version_key=version_key,
            total_documents=len(documents),
            classified_documents=len(assignments),
            low_confidence_documents=low_confidence,
            language_counts=dict(languages),
            leaf_counts=dict(leaves),
            completed_at=completed_at,
        )

    def tree(self, space_id: str) -> TaxonomyTreeView | None:
        payload = self.repository.active_tree(space_id)
        if payload is None:
            return None
        nodes_by_parent: dict[str | None, list[dict[str, Any]]] = {}
        for node in payload["nodes"]:
            nodes_by_parent.setdefault(node["parent_id"], []).append(node)

        def build(node: dict[str, Any]) -> TaxonomyNodeView:
            return TaxonomyNodeView(
                id=node["id"],
                code=node["code"],
                level=node["level"],
                name_zh=node["name_zh"],
                name_en=node["name_en"],
                description_zh=node["description_zh"],
                description_en=node["description_en"],
                document_count=node["document_count"],
                children=[
                    build(child)
                    for child in nodes_by_parent.get(node["id"], [])
                ],
            )

        version = payload["version"]
        return TaxonomyTreeView(
            space_id=space_id,
            version_id=version["id"],
            version_key=version["version_key"],
            status=version["status"],
            classified_documents=version["document_count"],
            generated_at=version["published_at"],
            nodes=[build(node) for node in nodes_by_parent.get(None, [])],
        )

    def document(
        self, document_id: str, space_id: str
    ) -> DocumentClassificationView | None:
        payload = self.repository.document_classification(
            document_id, space_id
        )
        if payload is None:
            return None
        rows = payload["rows"]
        return DocumentClassificationView(
            document_id=document_id,
            space_id=space_id,
            version_key=payload["version"]["version_key"],
            path_zh=[row["name_zh"] for row in rows],
            path_en=[row["name_en"] for row in rows],
            confidence=min(row["confidence"] for row in rows),
            evidence=self._merge_evidence(rows),
            reviewed=all(bool(row["reviewed"]) for row in rows),
        )

    def documents_for_node(
        self,
        space_id: str,
        node_code: str,
        limit: int = 100,
    ) -> list[ClassifiedDocumentItem]:
        return [
            ClassifiedDocumentItem(
                id=row["id"],
                title=row["title"] or row["file_name"],
                file_name=row["file_name"],
                language=row["language"] or "unknown",
                authors=json_loads_list(row["authors_json"]),
                year=row["year"],
                doi=row["doi"],
                confidence=row["confidence"],
            )
            for row in self.repository.documents_for_node(
                space_id,
                node_code,
                limit,
            )
        ]

    def _classify_document(self, document: dict[str, Any]) -> dict[str, Any]:
        title = self._clean_text(document.get("title") or document["file_name"])
        abstract = self._clean_text(
            " ".join(
                part
                for part in (
                    document.get("abstract") or "",
                    document.get("full_text") or "",
                )
                if part
            )[:50000]
        )
        path: list[NodeSpec] = []
        scores: list[float] = []
        evidence: dict[str, object] = {
            "title": title,
            "levels": [],
        }
        parent: str | None = None
        margins: list[float] = []
        used_fallback = False
        for level in range(1, 4):
            candidates = self.children.get(parent, [])
            selected, score, margin, matched = self._select_node(
                candidates, title, abstract
            )
            path.append(selected)
            scores.append(round(score, 3))
            margins.append(margin)
            used_fallback = used_fallback or selected.fallback
            evidence["levels"].append(
                {
                    "level": level,
                    "code": selected.code,
                    "name_zh": selected.name_zh,
                    "name_en": selected.name_en,
                    "matched_terms": matched,
                    "score": round(score, 3),
                }
            )
            parent = selected.code
        total_score = sum(scores)
        confidence = (
            0.52
            + min(total_score, 30.0) * 0.009
            + min(sum(margins), 15.0) * 0.012
            - (0.10 if used_fallback else 0.0)
        )
        confidence = round(max(0.35, min(confidence, 0.96)), 4)
        return {
            "document_id": document["id"],
            "path_codes": [node.code for node in path],
            "scores": scores,
            "confidence": confidence,
            "evidence": evidence,
        }

    def _select_node(
        self, candidates: list[NodeSpec], title: str, abstract: str
    ) -> tuple[NodeSpec, float, float, list[str]]:
        scored: list[tuple[float, NodeSpec, list[str]]] = []
        fallback = next((node for node in candidates if node.fallback), None)
        for node in candidates:
            if node.fallback:
                continue
            score, matched = self._score_node(node, title, abstract)
            scored.append((score, node, matched))
        scored.sort(key=lambda item: item[0], reverse=True)
        if scored and scored[0][0] > 0:
            best = scored[0]
            second_score = scored[1][0] if len(scored) > 1 else 0.0
            return best[1], best[0], best[0] - second_score, best[2]
        if fallback is None:
            fallback = candidates[0]
        return fallback, 0.0, 0.0, []

    @classmethod
    def _score_node(
        cls, node: NodeSpec, title: str, abstract: str
    ) -> tuple[float, list[str]]:
        score = 0.0
        matched: list[str] = []
        for term in (*node.keywords_zh, *node.keywords_en):
            normalized = term.lower()
            title_hits = cls._term_count(title, normalized)
            abstract_hits = min(cls._term_count(abstract, normalized), 3)
            if title_hits or abstract_hits:
                matched.append(term)
                score += min(title_hits, 2) * 4.0
                score += abstract_hits * 1.25
        return score, list(dict.fromkeys(matched))

    @staticmethod
    def _term_count(text: str, term: str) -> int:
        if not text or not term:
            return 0
        if re.fullmatch(r"[a-z0-9-]+", term):
            return len(re.findall(rf"\b{re.escape(term)}\b", text))
        return text.count(term)

    @staticmethod
    def _clean_text(value: str) -> str:
        cleaned = html.unescape(value or "")
        if "â" in cleaned or "Ã" in cleaned:
            for encoding in ("cp1252", "latin-1"):
                try:
                    cleaned = cleaned.encode(encoding).decode("utf-8")
                    break
                except (UnicodeEncodeError, UnicodeDecodeError):
                    continue
        return re.sub(r"\s+", " ", cleaned).strip().lower()

    @staticmethod
    def _merge_evidence(rows: list[dict[str, Any]]) -> dict[str, object]:
        levels: list[object] = []
        title = ""
        for row in rows:
            data = json_loads(row["evidence_json"])
            title = str(data.get("title") or title)
            for level in data.get("levels", []):
                if isinstance(level, dict) and level.get("level") == row["level"]:
                    levels.append(level)
        return {"title": title, "levels": levels}

    @staticmethod
    def _node_rows() -> list[dict[str, Any]]:
        return [
            {
                "code": node.code,
                "parent_code": node.parent_code,
                "level": node.level,
                "name_zh": node.name_zh,
                "name_en": node.name_en,
                "description_zh": f"{node.name_zh}分类",
                "description_en": f"Category for {node.name_en}",
                "keywords_zh": list(node.keywords_zh),
                "keywords_en": list(node.keywords_en),
                "sort_order": index,
            }
            for index, node in enumerate(NODES)
        ]


def json_loads(value: str) -> dict[str, Any]:
    import json

    try:
        loaded = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def json_loads_list(value: str) -> list[str]:
    import json

    try:
        loaded = json.loads(value or "[]")
    except json.JSONDecodeError:
        return []
    return [str(item) for item in loaded] if isinstance(loaded, list) else []
