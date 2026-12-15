"""Typed semester API; streamed imports are processed entirely off the event loop."""
from pathlib import Path
from typing import Annotated
from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import planner
from . import planner_contracts as models
from .planner_http import PlannerRoute, revision, error_response
from .resources import LessonTemplate, ResourceCatalog
from .assets import Assets

ERRORS={status:{'model':models.ApiError,'description':description} for status,description in {
    400:'Недопустимая операция или формат If-Match',404:'Объект не найден',
    409:'Устаревшая ревизия или пересечение занятий',422:'Ошибка схемы, параметров или обязательного If-Match',
    500:'Ошибка сервиса; данные не сбрасываются'}.items()}
router=APIRouter(route_class=PlannerRoute,responses=ERRORS)
STATIC=Path(__file__).parent/'static'
ASSETS=Assets(STATIC)
OptionalMatch=Annotated[str|None,Header(max_length=32,description='Необязательная ревизия. Если передана, должна совпасть с текущей.')]
RequiredMatch=Annotated[str,Header(max_length=32,description='Обязательная текущая ревизия из GET /api/planner (поле revision или ETag). Число либо число в двойных кавычках; без *, W/ и списков. Несовпадение: 409.')]


def etag(response,number):
    response.headers['ETag']=f'"{number}"'


@router.get('/',include_in_schema=False)
def editor():return ASSETS.page('index.html')


@router.get('/print',include_in_schema=False)
def print_view():return ASSETS.page('print.html')


@router.api_route('/static/'+ASSETS.version+'/{path:path}',methods=['GET','HEAD'],include_in_schema=False)
def versioned_asset(path:str,request:Request):return ASSETS.response(path,request)


@router.get('/api/planner',tags=['Planner'],response_model=models.PlannerView)
def get_planner(response:Response):
    data=planner.view();etag(response,data['revision']);return data


@router.post('/api/planner/lessons',tags=['Planner'],status_code=201,response_model=models.LessonResult)
def create_lesson(body:planner.LessonDraft,response:Response,if_match:OptionalMatch=None):
    data=planner.put_lesson(body,expected=revision(if_match));etag(response,data['revision']);return data


@router.put('/api/planner/lessons/{lesson_id}',tags=['Planner'],response_model=models.LessonResult)
def replace_lesson(lesson_id:str,body:planner.LessonDraft,response:Response,if_match:RequiredMatch):
    data=planner.put_lesson(body,lesson_id=lesson_id,expected=revision(if_match));etag(response,data['revision']);return data


@router.delete('/api/planner/lessons/{lesson_id}',tags=['Planner'],response_model=models.RevisionResult)
def remove_lesson(lesson_id:str,response:Response,if_match:RequiredMatch):
    data=planner.delete_lesson(lesson_id,expected=revision(if_match));etag(response,data['revision']);return data


@router.post('/api/planner/check',tags=['Planner'],response_model=models.CheckResult)
def check_lesson(body:planner.LessonDraft,exclude_id:str|None=None):return planner.check_lesson(body,exclude_id)


@router.put('/api/planner/settings',tags=['Planner'],response_model=models.PlannerView)
def settings(body:planner.Settings,response:Response,if_match:RequiredMatch):
    data=planner.update_settings(body,expected=revision(if_match));etag(response,data['revision']);return data


@router.get('/api/planner/export',tags=['Planner'],response_model=planner.ImportDocument,
            description='Экспорт активного расписания schema_version=2; архив периодов и именованные версии сохраняются полной SQLite-копией; до 1000 занятий, канонический UTF-8 JSON не более 2 000 000 байт.')
def export():
    return Response(planner.serialize_document(planner.export_document()),media_type='application/json',
                    headers={'Content-Disposition':'attachment; filename="semester-schedule.json"'})


def _import_response(raw,expected):
    result=planner.import_json(raw,expected=expected)
    # Validate/serialize the potentially large result in this worker too.
    data=models.PlannerView.model_validate(result).model_dump(mode='json')
    return JSONResponse(content=data,headers={'ETag':f'"{data["revision"]}"'})


@router.post('/api/planner/import',tags=['Planner'],response_model=models.PlannerView,
    description='Атомарная замена всего расписания. Принимает версии JSON 1/2, сохраняет 2. Требует If-Match. Максимум 2 000 000 байт входного тела и канонического экспорта; 1000 занятий. Валидация, конфликты, SQLite и ответ выполняются в рабочем потоке.',
    openapi_extra={'requestBody':{'required':True,'content':{'application/json':{'schema':{'$ref':'#/components/schemas/ImportDocument'}}}},'x-max-body-bytes':2_000_000},
    responses={413:{'model':models.ApiError,'description':'Тело превышает 2 000 000 байт'}})
async def import_document(request:Request,if_match:RequiredMatch):
    expected=revision(if_match)
    limit=planner.MAX_DOCUMENT_BYTES
    length=request.headers.get('content-length')
    if length is not None:
        if not length.isdecimal():raise ValueError('Некорректный Content-Length')
        if int(length)>limit:return error_response(413,'Файл превышает 2 МБ.','payload_too_large')
    raw=bytearray()
    async for chunk in request.stream():
        if len(raw)+len(chunk)>limit:return error_response(413,'Файл превышает 2 МБ.','payload_too_large')
        raw.extend(chunk)
    return await run_in_threadpool(_import_response,bytes(raw),expected)


@router.get('/api/planner/sheet.svg',tags=['Planner'],response_class=Response,
            responses={200:{'content':{'image/svg+xml':{'schema':{'type':'string'}}},'description':'SVG с текущими фильтрами'}})
def sheet(day:str|None=None,week:int=Query(0,ge=0,le=30),group:str|None=None,
          course:str|None=Query(None,max_length=80),search:str=Query('',max_length=1000)):
    return Response(planner.render_sheet(day=day,week=week,group=group,course=course,search=search),
        media_type='image/svg+xml',headers={'Content-Disposition':'inline; filename="schedule.svg"'})


@router.post('/api/planner/publish',tags=['Planner'],status_code=202,response_model=planner.PublicationState)
def publish(if_match:OptionalMatch=None):return planner.request_publication(expected=revision(if_match))


@router.get('/api/planner/publication',tags=['Planner'],response_model=planner.PublicationState|None)
def publication():return planner.publication_status()


@router.get('/api/planner/history',tags=['Planner'],response_model=models.History)
def history():return {'revisions':planner.history()}


@router.get('/api/planner/history/{revision_id}',tags=['Planner'],response_model=models.AcademicSnapshot)
def historical(revision_id:int):return planner.historical(revision_id)


@router.post('/api/planner/history/{revision_id}/restore',tags=['Planner'],response_model=models.PlannerView)
def restore_historical(revision_id:int,response:Response,if_match:RequiredMatch):
    data=planner.restore_revision(revision_id,expected=revision(if_match));etag(response,data['revision']);return data


@router.get('/api/planner/resources',tags=['Resources'],response_model=models.CatalogResult)
def catalog(response:Response):
    data=planner.resource_catalog();etag(response,data['revision']);return data


@router.put('/api/planner/resources',tags=['Resources'],response_model=models.PlannerView)
def update_catalog(body:ResourceCatalog,response:Response,if_match:RequiredMatch):
    data=planner.update_resources(body,expected=revision(if_match));etag(response,data['revision']);return data


@router.put('/api/planner/templates',tags=['Resources'],response_model=models.PlannerView)
def update_templates(body:list[LessonTemplate],response:Response,if_match:RequiredMatch):
    data=planner.update_templates(body,expected=revision(if_match));etag(response,data['revision']);return data


@router.get('/api/planner/publications/{job_id}/diagnostic',tags=['Planner'],response_model=models.PublicationDiagnostic)
def publication_diagnostic(job_id:str):return planner.publication_diagnostic(job_id)


from . import planner_periods


@router.post('/api/planner/periods',tags=['Periods'],status_code=201,response_model=models.PlannerView)
def create_period(body:planner_periods.NewPeriod,response:Response,if_match:RequiredMatch):
    data=planner_periods.create_period(body,revision(if_match));etag(response,data['revision']);return data


@router.post('/api/planner/periods/{period_id}/activate',tags=['Periods'],response_model=models.PlannerView)
def activate_period(period_id:str,response:Response,if_match:RequiredMatch):
    data=planner_periods.activate_period(period_id,revision(if_match));etag(response,data['revision']);return data


@router.post('/api/planner/versions',tags=['Periods'],status_code=201,response_model=models.PlannerView)
def save_version(body:planner_periods.NewVersion,response:Response,if_match:RequiredMatch):
    data=planner_periods.save_version(body,revision(if_match));etag(response,data['revision']);return data


@router.post('/api/planner/versions/{version_id}/restore',tags=['Periods'],response_model=models.PlannerView)
def restore_version(version_id:str,response:Response,if_match:RequiredMatch):
    data=planner_periods.restore_version(version_id,revision(if_match));etag(response,data['revision']);return data


@router.delete('/api/planner/versions/{version_id}',tags=['Periods'],response_model=models.PlannerView)
def delete_version(version_id:str,response:Response,if_match:RequiredMatch):
    data=planner_periods.delete_version(version_id,revision(if_match));etag(response,data['revision']);return data
