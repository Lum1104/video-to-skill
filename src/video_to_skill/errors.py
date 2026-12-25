class VideoToSkillError(Exception):
    """Base class for expected, user-actionable failures."""


class ConfigurationError(VideoToSkillError):
    """Configuration is missing or invalid."""


class DependencyError(VideoToSkillError):
    """A required external program or optional backend is unavailable."""


class SourceError(VideoToSkillError):
    """An input source cannot be inspected or materialized."""


class ProcessingError(VideoToSkillError):
    """A media-processing stage failed."""


class AuthorCompilationError(ProcessingError):
    """Structurally invalid authored content requires an Author revision."""


class ValidationError(VideoToSkillError):
    """A generated skill violates the package contract."""


class RateLimitedError(ProcessingError):
    """YouTube refused further requests (HTTP 429); retrying now only prolongs the block."""
