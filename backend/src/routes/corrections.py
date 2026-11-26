from typing import Any

from fastapi import APIRouter, Body

from src.controllers.dependencies import Actor, Db, Writer
from src.services import corrections

router = APIRouter(prefix='/corrections')


@router.get('')
def list_all(session: Db, actor: Actor, dataset_id: int | None = None):
    return corrections.list_corrections(session, dataset_id)


@router.post('', status_code=200)
def create(session: Db, actor: Writer, payload: Any = Body(...)):
    if isinstance(payload, list):
        if not payload or not isinstance(payload[0], dict) or 'dataset_id' not in payload[0]:
            raise ValueError('批量更正的每条记录都必须包含 dataset_id')
        dataset_id = payload[0]['dataset_id']
        return corrections.correct_many(session, dataset_id, payload, actor)
    if not isinstance(payload, dict):
        raise ValueError('更正请求格式不正确')

    dataset_id = payload.get('dataset_id')
    if not isinstance(dataset_id, int):
        raise ValueError('更正请求必须包含整数 dataset_id')

    if 'corrections' in payload or 'items' in payload:
        items = payload.get('corrections') or payload.get('items')
        return corrections.correct_many(session, dataset_id, items, actor, payload)

    part_id = payload.get('part_id')
    if not isinstance(part_id, str) or not part_id:
        raise ValueError('更正请求必须包含 part_id')
    return corrections.correct_record(session, dataset_id, part_id, payload, actor)
