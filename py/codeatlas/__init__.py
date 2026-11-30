"""CodeAtlas：把代码仓的跨层链路变成可读的图、可查的接口、可推理的本体。

零第三方依赖，只需要 Python 3.9+。
"""

__version__ = "0.2.0"

from .model import Graph  # noqa: F401
from .pipeline import BuildResult, build, load_cached, write_outputs  # noqa: F401
from .trace import Tracer, narrate, to_mermaid  # noqa: F401
from . import ontology  # noqa: F401
