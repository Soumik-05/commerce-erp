"""Imports every models file, so Base.metadata knows all tables before mappers configure, create_all runs or
Alembic compares (used by main.py and alembic/env.py)."""
from app.core import audit, idempotency, mail, numbering  # noqa: F401
from app.modules.catalog import models as catalog_models  # noqa: F401
from app.modules.finance import models as finance_models  # noqa: F401
from app.modules.identity import models as identity_models  # noqa: F401
from app.modules.inventory import models as inventory_models  # noqa: F401
from app.modules.partners import models as partners_models  # noqa: F401
from app.modules.procurement import models as procurement_models  # noqa: F401
from app.modules.production import models as production_models  # noqa: F401
from app.modules.sales import models as sales_models  # noqa: F401
