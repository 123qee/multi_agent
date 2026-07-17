"""Evidence-first enterprise and industry research sub-agent."""

import sys

if sys.version_info[:2] != (3, 12):
    raise RuntimeError(
        f"cmb-research-agent requires Python 3.12.x; current={sys.version_info.major}.{sys.version_info.minor}"
    )

from .agent import ResearchAgent, run_research
from .schemas import ResearchPackage, ResearchTask
from .workflow import ResearchWorkflow

__all__ = [
    "ResearchAgent",
    "ResearchPackage",
    "ResearchTask",
    "ResearchWorkflow",
    "run_research",
]
__version__ = "0.2.0"
