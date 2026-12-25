from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.dependencies.auth import require_roles
from app.models.category import Category
from app.models.user import User, UserRole
from app.schemas.event import CategoryOut
from app.services import category_service

router = APIRouter(prefix="/categories", tags=["categories"])


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)


@router.get("", response_model=list[CategoryOut])
def list_categories(db: Session = Depends(get_db)) -> list[Category]:
    return category_service.list_categories(db)


@router.post("", status_code=201, response_model=CategoryOut)
def create_category(
    data: CategoryCreate,
    user: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> Category:
    category = category_service.create_category(
        db, name=data.name, description=data.description
    )
    return category
