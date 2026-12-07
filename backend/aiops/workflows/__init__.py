from .cover_letter import CoverLetter, CoverLetterEvaluation

REGISTRY = {w.name: w for w in (CoverLetter(), CoverLetterEvaluation())}
