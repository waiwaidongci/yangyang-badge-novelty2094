"""Register all SQLAlchemy tables in every entry point using this package."""

from .account import Account
from .audit import Audit
from .correction import RecordCorrection
from .dataset import Dataset
from .review import Review
from .run import Run

__all__ = ['Account', 'Audit', 'Dataset', 'RecordCorrection', 'Review', 'Run']
