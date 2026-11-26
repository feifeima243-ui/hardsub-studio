"""对外暴露的契约入口。"""

from .base import SCHEMA_VERSION, HsrModel, Versioned, canonical_json
from .media import AudioStream, Shot, VideoMeta, VideoStream
from .reports import ArtifactRecord, QCReport, QcIssue, RunManifest, StageRecord, StageStatus
from .schema import SchemaMismatch, check_version, load_versioned
from .subtitles import (
    BBox,
    BoundarySource,
    GlyphClass,
    Keyframe,
    Lang,
    Segment,
    StyleHint,
    Subtitles,
)

__all__ = [
    "SCHEMA_VERSION",
    "HsrModel",
    "Versioned",
    "canonical_json",
    "SchemaMismatch",
    "check_version",
    "load_versioned",
    "AudioStream",
    "VideoStream",
    "VideoMeta",
    "Shot",
    "ArtifactRecord",
    "RunManifest",
    "StageRecord",
    "StageStatus",
    "QCReport",
    "QcIssue",
    "BBox",
    "Keyframe",
    "StyleHint",
    "Segment",
    "Subtitles",
    "Lang",
    "BoundarySource",
    "GlyphClass",
]
