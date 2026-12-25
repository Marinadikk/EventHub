from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.models.category import Category
from app.utils.text import slugify


def list_categories(db: Session) -> list[Category]:
    stmt = select(Category).order_by(Category.name)
    return list(db.scalars(stmt))


def get_category(db: Session, category_id: UUID) -> Category:
    category = db.get(Category, category_id)
    if category is None:
        raise NotFoundError("Category not found")
    return category


def create_category(db: Session, *, name: str, description: str | None) -> Category:
    slug = slugify(name)
    if db.scalar(select(Category).where(Category.slug == slug)) is not None:
        raise ConflictError("Category with this name already exists")
    category = Category(name=name.strip(), slug=slug, description=description)
    db.add(category)
    db.commit()
    db.refresh(category)
    return category
