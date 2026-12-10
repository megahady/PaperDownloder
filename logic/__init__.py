"""PaperFetch logic: Qt-free download engine, parsers and helpers."""
from .system import *
from .identities import *
from .config import *
from .db import *
from .cluster import *
from .classify import *
from .doi import *
from .registry import *
from .pdf import *
from .parsers import *
from .crossref import *
from .http import *
from .scihub import *
from .browser import *
from .engine import *
from .report import *
from .finder import *

from .system import __all__ as _all__system
from .identities import __all__ as _all__identities
from .config import __all__ as _all__config
from .db import __all__ as _all__db
from .cluster import __all__ as _all__cluster
from .classify import __all__ as _all__classify
from .doi import __all__ as _all__doi
from .registry import __all__ as _all__registry
from .pdf import __all__ as _all__pdf
from .parsers import __all__ as _all__parsers
from .crossref import __all__ as _all__crossref
from .http import __all__ as _all__http
from .scihub import __all__ as _all__scihub
from .browser import __all__ as _all__browser
from .engine import __all__ as _all__engine
from .report import __all__ as _all__report
from .finder import __all__ as _all__finder
_ALL = []
_ALL += _all__system
_ALL += _all__identities
_ALL += _all__config
_ALL += _all__db
_ALL += _all__cluster
_ALL += _all__classify
_ALL += _all__doi
_ALL += _all__registry
_ALL += _all__pdf
_ALL += _all__parsers
_ALL += _all__crossref
_ALL += _all__http
_ALL += _all__scihub
_ALL += _all__browser
_ALL += _all__engine
_ALL += _all__report
_ALL += _all__finder
__all__ = sorted(set(_ALL)); del _ALL
