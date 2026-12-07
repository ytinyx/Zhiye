from ipaddress import ip_address

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, SecretStr

from app.conf.chat_model_catalog import CatalogError, chat_model_catalog
from app.lm.provider_connection import (
    ProviderConnectionError,
    discover_models,
    normalize_base_url,
    verify_model,
)


def require_local_workbench(request: Request) -> None:
    try:
        local_client = request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        local_client = False
    origin = request.headers.get("origin")
    expected_origin = f"{request.url.scheme}://{request.url.netloc}"
    if (
        not local_client
        or request.url.hostname not in {"127.0.0.1", "localhost", "::1"}
        or (origin is not None and origin != expected_origin)
    ):
        raise HTTPException(status_code=403, detail="请从本机知页页面使用此功能。")


class SettingsRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                raise HTTPException(status_code=422, detail="请检查模型设置表单。") from error
            except ProviderConnectionError as error:
                raise HTTPException(status_code=error.status_code, detail=error.detail) from error
            except CatalogError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error

        return handle


router = APIRouter(
    prefix="/settings/models",
    dependencies=[Depends(require_local_workbench)],
    route_class=SettingsRoute,
)


class ProviderConnection(BaseModel):
    id: str | None = Field(default=None, max_length=128)
    base_url: str = Field(min_length=1, max_length=2048)
    api_key: SecretStr | None = Field(default=None, max_length=4096)


class ProviderForm(ProviderConnection):
    name: str = Field(min_length=1, max_length=128)
    models: list[str] = Field(min_length=1, max_length=64)


class DefaultModelForm(BaseModel):
    model: str = Field(min_length=1, max_length=512)


def resolve_connection(form: ProviderConnection):
    base_url = normalize_base_url(form.base_url)
    existing = chat_model_catalog.get_provider_record(form.id) if form.id else None
    if form.id and existing is None:
        raise HTTPException(status_code=404, detail="供应商已不存在，请刷新设置。")

    api_key = form.api_key.get_secret_value().strip() if form.api_key else ""
    if not api_key and existing and existing.base_url == base_url:
        api_key = chat_model_catalog.unlock_provider(existing).api_key
    if not api_key:
        raise HTTPException(status_code=422, detail="请输入适用于当前接口地址的 API Key。")
    return base_url, api_key, existing


@router.get("")
def get_model_settings():
    return chat_model_catalog.settings()


@router.post("/discover")
def get_provider_models(form: ProviderConnection):
    base_url, api_key, _ = resolve_connection(form)
    return {"models": discover_models(base_url, api_key)}


@router.post("/providers")
def test_and_save_provider(form: ProviderForm):
    name = form.name.strip()
    models = list(dict.fromkeys(model.strip() for model in form.models))
    if not name or any(not model or len(model) > 256 or not model.isprintable() for model in models):
        raise HTTPException(status_code=422, detail="请填写供应商名称和有效的模型 ID。")
    base_url, api_key, existing = resolve_connection(form)
    for model in models:
        verify_model(base_url, api_key, model)

    return chat_model_catalog.save_provider(name, base_url, api_key, models, provider_id=form.id, expected=existing)


@router.put("/default")
def set_default_model(form: DefaultModelForm):
    return chat_model_catalog.set_default(form.model)


@router.delete("/providers/{provider_id}")
def delete_model_provider(provider_id: str):
    return chat_model_catalog.delete_provider(provider_id)
