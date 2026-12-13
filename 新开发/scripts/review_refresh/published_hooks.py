"""Wire only the edition-local records and approved calculation adapters."""
from pathlib import Path


def install():
    import evidence
    import fixaxis
    import fix167
    import death415
    root = Path(__file__).resolve().parent.parent
    evidence.ROOT = root
    evidence.OUT = root / "citations"
    fix167.OUT = root / "cases167"
    evidence.install()
    fixaxis.install()
    fix167.install()
    death415.install()
