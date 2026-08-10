from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request, status

from backend.schemas.document import (
    DocumentCard,
    DocumentCardUpdate,
    DocumentDetail,
    DocumentSummary,
    ImportBatch,
    ImportCreate,
    LibraryPreviewRequest,
    LibraryPreviewResponse,
    LibraryStats,
    ResearchSpace,
    ResearchSpaceCreate,
)

router = APIRouter(tags=["library"])


@router.get("/spaces", response_model=list[ResearchSpace])
def list_spaces(request: Request) -> list[ResearchSpace]:
    return request.app.state.document_repository.list_spaces()


@router.post("/spaces", response_model=ResearchSpace, status_code=201)
def create_space(
    payload: ResearchSpaceCreate, request: Request
) -> ResearchSpace:
    return request.app.state.document_repository.create_space(
        payload.name, payload.discipline, payload.research_question
    )


@router.post("/library/preview", response_model=LibraryPreviewResponse)
def preview_library(
    payload: LibraryPreviewRequest, request: Request
) -> LibraryPreviewResponse:
    return request.app.state.library_service.preview(payload)


@router.post("/library/import", response_model=ImportBatch, status_code=202)
def import_library(payload: ImportCreate, request: Request) -> ImportBatch:
    return request.app.state.library_service.start_import(payload)


@router.get("/imports/{batch_id}", response_model=ImportBatch)
def get_import_batch(batch_id: str, request: Request) -> ImportBatch:
    batch = request.app.state.document_repository.get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="导入批次不存在")
    return batch


@router.get("/documents", response_model=list[DocumentSummary])
def list_documents(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    document_status: str | None = Query(default=None, alias="status"),
    query: str | None = Query(default=None, max_length=200),
) -> list[DocumentSummary]:
    return request.app.state.document_repository.list_documents(
        limit=limit,
        offset=offset,
        status=document_status,
        query=query,
    )


@router.get("/documents/{document_id}", response_model=DocumentDetail)
def get_document(document_id: str, request: Request) -> DocumentDetail:
    document = request.app.state.document_repository.get_document(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return document


@router.put("/documents/{document_id}/card", response_model=DocumentCard)
def update_document_card(
    document_id: str,
    payload: DocumentCardUpdate,
    request: Request,
) -> DocumentCard:
    if request.app.state.document_repository.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return request.app.state.document_repository.update_card(
        document_id, payload.model_dump()
    )


@router.delete(
    "/documents/{document_id}/parsed-content",
    status_code=status.HTTP_204_NO_CONTENT,
)
def clear_parsed_content(document_id: str, request: Request) -> None:
    removed = request.app.state.document_repository.clear_parsed_content(
        document_id
    )
    if not removed:
        raise HTTPException(status_code=404, detail="文献不存在")
    request.app.state.audit_service.record(
        "parsed_content_cleared",
        "success",
        {"document_id": document_id},
    )


@router.get("/library/stats", response_model=LibraryStats)
def library_stats(request: Request) -> LibraryStats:
    return request.app.state.document_repository.stats()
