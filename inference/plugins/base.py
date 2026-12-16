"""The plug-in interface (#95). A plug-in is one calculation the worker can run."""
from dataclasses import dataclass, field
from typing import Optional

SUCCESSFUL, FAILED = 'SUCCESSFUL', 'FAILED'


@dataclass
class Outcome:
    """One run's outcome. `result` is what STZ stores and shows (free-form while it settles); `extra` goes
    into the run's provenance manifest (dropped points, counts, timings)."""
    status: str
    result: Optional[dict] = None
    message: str = ''
    extra: dict = field(default_factory=dict)

    @classmethod
    def failed(cls, message, **extra):
        return cls(FAILED, None, message, extra)


class Plugin:
    """Subclass and register in plugins/__init__.py.

    name     -- the calculation's name in STZ (CalculationRun.Calculation), e.g. 'seldon'
    version  -- what produced a result: STZ records it with every run, and a change of version tells the
                page a newer model is available. Include everything that changes results (code tag,
                model config, weights revision).
    load()   -- once, at worker start (load the model)
    run()    -- a batch of input documents -> one Outcome per document, in order. A document the plug-in
                can't use is an Outcome.failed, not an exception; an exception fails the whole batch.
    """
    name = None

    def version(self):
        raise NotImplementedError

    def load(self):
        pass

    def run(self, documents):
        raise NotImplementedError
