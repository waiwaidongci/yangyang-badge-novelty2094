from typing import Any

from fastapi import APIRouter, Body, Query

from src.controllers.dependencies import Actor, Db, Writer
from src.schemas.datasets import DatasetImport, DatasetInfo
from src.services import corrections
from src.services.catalog import get_dataset, import_dataset, list_datasets, overview

router = APIRouter(prefix='/datasets')


@router.get('', response_model=list[DatasetInfo])
def datasets(session: Db, actor: Actor):
    return list_datasets(session)


@router.get('/{dataset_id}')
def detail(dataset_id: int, session: Db, actor: Actor,
           offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
    dataset = get_dataset(session, dataset_id)
    return {**overview(dataset), 'revision': dataset.revision,
            'rows': dataset.rows[offset:offset + limit]}


@router.post('', response_model=DatasetInfo, status_code=201)
def insert(payload: DatasetImport, session: Db, actor: Writer):
    return import_dataset(session, payload, actor.id)


@router.put('/{dataset_id}', status_code=200)
@router.patch('/{dataset_id}', status_code=200)
def replace_ledger(session: Db, actor: Writer, dataset_id: int, payload: Any = Body(...)):
    if isinstance(payload, list):
        return corrections.replace_dataset_csv(
            session, dataset_id, {'rows': payload}, actor)
    if isinstance(payload, dict) and ('corrections' in payload or 'items' in payload):
        items = payload.get('corrections') or payload.get('items')
        return corrections.correct_many(session, dataset_id, items, actor, payload)
    return corrections.replace_dataset_csv(session, dataset_id, payload, actor)


@router.get('/{dataset_id}/corrections')
@router.get('/{dataset_id}/readings/history')
def correction_history(dataset_id: int, session: Db, actor: Actor):
    get_dataset(session, dataset_id)
    return corrections.list_corrections(session, dataset_id)


@router.post('/{dataset_id}/corrections', status_code=200)
@router.post('/{dataset_id}/readings', status_code=200)
def create_correction(session: Db, actor: Writer, dataset_id: int,
                      payload: Any = Body(...)):
    if isinstance(payload, list):
        return corrections.correct_many(session, dataset_id, payload, actor)
    if isinstance(payload, dict) and ('corrections' in payload or 'items' in payload):
        return corrections.correct_many(
            session, dataset_id, payload.get('corrections') or payload.get('items'),
            actor, payload)
    if not isinstance(payload, dict):
        raise ValueError('更正请求格式不正确')
    part_id = payload.get('part_id')
    if not isinstance(part_id, str) or not part_id:
        raise ValueError('更正请求必须包含 part_id')
    return corrections.correct_record(session, dataset_id, part_id, payload, actor)


@router.patch('/{dataset_id}/records/{part_id}', status_code=200)
@router.put('/{dataset_id}/records/{part_id}', status_code=200)
@router.patch('/{dataset_id}/readings/{part_id}', status_code=200)
@router.put('/{dataset_id}/readings/{part_id}', status_code=200)
@router.patch('/{dataset_id}/rows/{part_id}', status_code=200)
@router.put('/{dataset_id}/rows/{part_id}', status_code=200)
def correct_record(dataset_id: int, part_id: str, payload: dict, session: Db, actor: Writer):
    return corrections.correct_record(session, dataset_id, part_id, payload, actor)
