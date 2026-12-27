"""The shared data model. One Paper == one row in the papers table."""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
import time


class PdfStatus(str, Enum):
    NONE = "none"
    DOWNLOADED = "downloaded"
    FAILED = "failed"
    MANUAL_NEEDED = "manual_needed"   # OA routes exhausted -> use your library portal


@dataclass
class Paper:
    pmid: str
    title: str = ""
    authors: str = ""
    journal: str = ""
    year: Optional[int] = None
    doi: Optional[str] = None
    abstract: str = ""
    stream: Optional[str] = None          # user-defined stream id
    triage_tag: Optional[str] = None      # core / keep / maybe
    pdf_status: str = PdfStatus.NONE.value
    pdf_path: Optional[str] = None
    pdf_source: Optional[str] = None      # unpaywall / europepmc / manual
    notes_status: str = "none"            # column kept; never transitions yet
    raw: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    archived_at: Optional[float] = None           # local organization, not screening
