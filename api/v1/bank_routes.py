"""Bank configuration API routes."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from schemas.bank_schemas import (
    BankConfigCreate,
    BankConfigListResponse,
    BankConfigResponse,
    BankConfigUpdate,
)
from services import bank_config_service as service

router = APIRouter(prefix="/api/v1/banks", tags=["banks"])


@router.get("", response_model=BankConfigListResponse)
async def list_banks(active_only: bool = False, db: AsyncSession = Depends(get_db)):
    banks = await service.get_all_banks(db, active_only=active_only)
    return BankConfigListResponse(
        banks=[BankConfigResponse.model_validate(b) for b in banks],
        total=len(banks),
    )


@router.get("/options", response_class=HTMLResponse)
async def list_banks_options(db: AsyncSession = Depends(get_db)):
    """Return bank options as HTML <option> elements for select dropdown."""
    banks = await service.get_all_banks(db, active_only=True)
    options = [f'<option value="{b.id}">{b.display_name}</option>' for b in banks]
    return "\n".join(options)


@router.get("/sync", response_model=BankConfigListResponse)
async def sync_banks_from_yaml(db: AsyncSession = Depends(get_db)):
    """Reload bank configs from config/banks/*.yaml into database."""
    count = await service.sync_yaml_to_db(db)
    banks = await service.get_all_banks(db)
    return BankConfigListResponse(
        banks=[BankConfigResponse.model_validate(b) for b in banks],
        total=len(banks),
    )


@router.get("/{bank_name}", response_model=BankConfigResponse)
async def get_bank(bank_name: str, db: AsyncSession = Depends(get_db)):
    bank = await service.get_bank_by_name(db, bank_name)
    if not bank:
        raise HTTPException(status_code=404, detail=f"Bank '{bank_name}' not found")
    return BankConfigResponse.model_validate(bank)


@router.post("", response_model=BankConfigResponse, status_code=201)
async def create_bank(data: BankConfigCreate, db: AsyncSession = Depends(get_db)):
    existing = await service.get_bank_by_name(db, data.bank_name)
    if existing:
        raise HTTPException(status_code=409, detail=f"Bank '{data.bank_name}' already exists")
    return BankConfigResponse.model_validate(await service.create_bank(db, data))


@router.put("/{bank_name}", response_model=BankConfigResponse)
async def update_bank(bank_name: str, data: BankConfigUpdate, db: AsyncSession = Depends(get_db)):
    bank = await service.update_bank(db, bank_name, data)
    if not bank:
        raise HTTPException(status_code=404, detail=f"Bank '{bank_name}' not found")
    return BankConfigResponse.model_validate(bank)


@router.delete("/{bank_name}", status_code=204)
async def delete_bank(bank_name: str, db: AsyncSession = Depends(get_db)):
    deleted = await service.delete_bank(db, bank_name)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Bank '{bank_name}' not found")


@router.put("/{bank_name}/toggle", response_model=BankConfigResponse)
async def toggle_bank(bank_name: str, db: AsyncSession = Depends(get_db)):
    bank = await service.toggle_bank(db, bank_name)
    if not bank:
        raise HTTPException(status_code=404, detail=f"Bank '{bank_name}' not found")
    return BankConfigResponse.model_validate(bank)
