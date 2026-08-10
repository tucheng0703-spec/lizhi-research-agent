from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.schemas.classification import (
    ClassifiedDocumentItem,
    ClassificationRebuildRequest,
    ClassificationRebuildResult,
    DocumentClassificationView,
    TaxonomyTreeView,
)
from backend.security.admin import require_admin

router = APIRouter(tags=["bilingual-classification"])


@router.get("/classification/tree", response_model=TaxonomyTreeView)
def get_classification_tree(
    request: Request,
    space_id: str = Query(min_length=1),
) -> TaxonomyTreeView:
    tree = request.app.state.classification_service.tree(space_id)
    if tree is None:
        raise HTTPException(
            status_code=404,
            detail="该研究空间尚未生成分类数据",
        )
    return tree


@router.get(
    "/documents/{document_id}/classification",
    response_model=DocumentClassificationView,
)
def get_document_classification(
    document_id: str,
    request: Request,
    space_id: str = Query(min_length=1),
) -> DocumentClassificationView:
    classification = request.app.state.classification_service.document(
        document_id,
        space_id,
    )
    if classification is None:
        raise HTTPException(
            status_code=404,
            detail="该文献尚未生成分类数据",
        )
    return classification


@router.get(
    "/classification/nodes/{node_code}/documents",
    response_model=list[ClassifiedDocumentItem],
)
def get_documents_for_node(
    node_code: str,
    request: Request,
    space_id: str = Query(min_length=1),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[ClassifiedDocumentItem]:
    return request.app.state.classification_service.documents_for_node(
        space_id,
        node_code,
        limit,
    )


@router.post(
    "/admin/classification/rebuild",
    response_model=ClassificationRebuildResult,
)
def rebuild_classification(
    payload: ClassificationRebuildRequest,
    request: Request,
    _: None = Depends(require_admin),
) -> ClassificationRebuildResult:
    return request.app.state.classification_service.rebuild(
        payload.space_id,
        payload.version_key,
    )
