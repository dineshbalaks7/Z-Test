"""Generic base repository pattern for SQLAlchemy persistence."""

from typing import Generic, TypeVar

from sqlalchemy.orm import Session

from app.database.base import Base

ModelT = TypeVar("ModelT", bound=Base)


class BaseRepository(Generic[ModelT]):
    """Lightweight base repository encapsulating a SQLAlchemy session and model type."""

    def __init__(self, session: Session, model: type[ModelT]) -> None:
        self.session = session
        self.model = model

    def get_by_id(self, entity_id: object) -> ModelT | None:
        """Fetch an entity by primary key."""
        return self.session.get(self.model, entity_id)

