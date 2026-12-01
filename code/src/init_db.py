if __package__:
    from .database import Base, engine
    from . import models  # noqa: F401
else:
    from database import Base, engine
    import models  # noqa: F401


def init():
    """Create all database tables idempotently for the configured DATABASE_URL."""
    Base.metadata.create_all(bind=engine, checkfirst=True)
    print(f"Database tables ensured successfully for: {engine.url.render_as_string(hide_password=True)}")


if __name__ == "__main__":
    init()
