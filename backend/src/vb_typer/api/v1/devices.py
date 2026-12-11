"""Aparelhos conectados: lista, renomear e esquecer."""

from __future__ import annotations

from fastapi import APIRouter, status

from vb_typer.api.deps import ContainerDep
from vb_typer.domain.errors import NotFoundError
from vb_typer.schemas.devices import DevicePage, DeviceRead, DeviceRename

router = APIRouter(prefix="/devices", tags=["aparelhos"])


@router.get("", response_model=DevicePage)
def list_devices(container: ContainerDep) -> DevicePage:
    items = [DeviceRead.model_validate(item) for item in container.devices.list()]
    return DevicePage(
        items=items,
        total=len(items),
        online=sum(1 for item in items if item.online),
    )


@router.patch("/{device_id}", response_model=DeviceRead)
def rename_device(device_id: str, payload: DeviceRename, container: ContainerDep) -> DeviceRead:
    container.devices.rename(device_id, payload.name)
    for item in container.devices.list():
        if item["id"] == device_id:
            return DeviceRead.model_validate(item)
    raise NotFoundError("Aparelho não encontrado.")


@router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
def forget_device(device_id: str, container: ContainerDep) -> None:
    """Arquiva: some da lista, mas o histórico daquele aparelho continua."""
    container.devices.archive(device_id)
