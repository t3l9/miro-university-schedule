"""Semester HTTP policy: revision preconditions, error envelope, bounded import."""
import re
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from . import planner
from . import observability as obs
from .planner_contracts import ApiError
from .svg_text import xml_text


class InvalidRevision(ValueError):
    pass


def revision(value):
    if value is None:return None
    if not re.fullmatch(r'(?:0|[1-9][0-9]*)|"(?:0|[1-9][0-9]*)"',value):
        raise InvalidRevision('If-Match: укажите одну неотрицательную ревизию, например 7 или "7". Списки, W/ и * не поддерживаются.')
    return int(value.strip('"'))


def error_response(status,message,code,*,issues=(),conflicts=(),error_id=None):
    detail=[{'loc':list(issue['loc']),'msg':xml_text(issue['msg']),'type':issue['type']} for issue in issues]
    payload=ApiError(error=xml_text(message),code=code,detail=detail,conflicts=list(conflicts),request_id=obs.current().get('request_id'),error_id=error_id)
    return JSONResponse(status_code=status,content=payload.model_dump(mode='json'))


class PlannerRoute(APIRoute):
    def get_route_handler(self):
        inner=super().get_route_handler()
        async def handler(request:Request):
            try:
                return await inner(request)
            except RequestValidationError as exc:
                return error_response(422,'Проверьте параметры запроса.','validation_error',issues=exc.errors())
            except ValidationError as exc:
                issues=[{**issue,'loc':['body',*issue['loc']]} for issue in exc.errors()]
                return error_response(422,'Проверьте данные расписания.','validation_error',issues=issues)
            except InvalidRevision as exc:
                return error_response(400,str(exc),'invalid_revision')
            except planner.ConflictError as exc:
                return error_response(409,str(exc),'conflict',conflicts=exc.conflicts)
            except LookupError as exc:
                return error_response(404,str(exc),'not_found')
            except ValueError as exc:
                return error_response(400,str(exc),'invalid_operation')
            except Exception as exc:
                detail=obs.diagnostic(exc,'request')
                obs.event('request_failed',level=40,**detail)
                return error_response(500,'Внутренняя ошибка сервиса.','internal_error',error_id=detail['error_id'])
        return handler
