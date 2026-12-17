"""Repository for Application persistence."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.application import Application
from app.repositories.base import BaseRepository


class ApplicationRepository(BaseRepository[Application]):
    """Data access methods for registered target web applications."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, Application)

    def get_by_base_url(self, base_url: str) -> Application | None:
        """Fetch an application by its canonical base URL."""
        stmt = select(Application).where(Application.base_url == base_url)
        return self.session.scalar(stmt)

    def get_or_create(
        self,
        *,
        name: str,
        base_url: str,
        origin: str,
        description: str | None = None,
    ) -> Application:
        """Return an existing Application for base_url or create a new record."""
        existing = self.get_by_base_url(base_url)
        if existing is not None:
            if name and existing.name != name:
                existing.name = name
            if description is not None:
                existing.description = description
            self.session.flush()
            return existing

        app_record = Application(
            name=name,
            base_url=base_url,
            origin=origin,
            description=description,
        )
        self.session.add(app_record)
        self.session.flush()
        return app_record
