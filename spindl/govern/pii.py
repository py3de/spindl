"""Personal-data detection with Microsoft Presidio (Phase 0.7), tuned for technical documents.

Out of the box, NER-based detection finds hundreds of "persons" in a servo-motor manual: headings,
table-of-contents lines, product names. Three measures make it precise without losing real findings:

1. Context: a name or phone number only counts when a context word stands next to it ("Author:",
   "Ansprechpartner", "Tel.", or a job title after a name: "Jane Roe, Director"). NER alone scores 0.34, context adds 0.35; the threshold is 0.6.
   Luhn-valid "card numbers" occur in motor speed tables, so credit cards also need a payment word.
2. Shape: a person must look like a name (2-4 capitalised words, letters only).
3. Organisation contacts: vendor hotlines and role mailboxes (service@vendor) are kept as findings of
   category "organisation", but they are not personal data. A named mailbox (jane.roe@vendor) and a number
   right after a person's name stay personal, even next to a vendor's address.

Pages without any context word skip the expensive spaCy pass (only checksum-validated patterns run),
which is what makes a full scan of ~2,000 manual pages feasible on a laptop.

Tables are different: columns that hold personal data are declared in the source catalog
(`personal_data_columns`) instead of being guessed by NER from cell values.

Nothing here makes network calls: the e-mail validator's public-suffix list is the bundled snapshot.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from dataclasses import dataclass
from functools import lru_cache

import tldextract.tldextract as _tld

_tld.TLD_EXTRACTOR = _tld.TLDExtract(suffix_list_urls=(), cache_dir=None)  # offline: bundled snapshot only

from .. import paths  # noqa: E402
from .lang import detect_language  # noqa: E402

logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)

LANGS = ("en", "de")
NAME_SHAPE = re.compile(r"^[A-ZÄÖÜ][a-zäöüß]+(?:[ -][A-ZÄÖÜ][a-zäöüß]+){1,3}$")
MAX_CHUNK = 200_000  # characters per analyzer call, well below spaCy's 1,000,000 limit


@dataclass
class Finding:
    entity: str
    start: int            # offsets in the page text
    end: int
    page: int             # 1-based
    score: float
    recognizer: str
    category: str         # personal | organisation
    value: str            # kept in memory only; stored as a keyed hash and a masked preview


def _salt() -> bytes:
    """Key for hashing found values, so the inventory can count repeats without storing the values.
    Read from SPINDL_PII_SALT, else a random key kept next to the raw store (never committed)."""
    env = os.getenv("SPINDL_PII_SALT")
    if env:
        return env.encode()
    f = paths.BRONZE / ".pii_salt"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(os.urandom(32).hex().encode())
    return f.read_bytes().strip()


def value_hash(value: str) -> str:
    norm = re.sub(r"\s+", "", value).lower()
    return hmac.new(_salt(), norm.encode(), hashlib.sha256).hexdigest()[:16]


def mask(value: str) -> str:
    """'Erika Mustermann' -> 'E**** M*********', 'a.b@example.com' -> 'a**@e******.com'."""
    if "@" in value:
        local, _, domain = value.partition("@")
        dom, _, tld = domain.rpartition(".")
        return f"{local[:1]}{'*' * max(len(local) - 1, 2)}@{dom[:1]}{'*' * max(len(dom) - 1, 2)}.{tld}"
    return re.sub(r"(?<=\w)\w", "*", value)


class Detector:
    """Presidio analyzer for English and German, configured from the policy's personal_data section."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.thresholds = {e: v["min_score"] for e, v in cfg["entities"].items()}
        org = cfg["organisation_contacts"]
        self.org_domains = {d.lower() for d in org["domains"]}
        self.role_mailboxes = {m.lower() for m in org["role_mailboxes"]}
        self.org_names = re.compile("|".join(re.escape(n) for n in org["names"]), re.I)
        self.org_window = int(org.get("window_chars", 150))
        ctx = cfg["context"]
        self.person_ctx = [w.lower() for w in ctx["PERSON"]]
        self.phone_ctx = [w.lower() for w in ctx["PHONE_NUMBER"]]
        self._ctx_re = re.compile(r"\b(" + "|".join(re.escape(w) for w in self.person_ctx) + r")\b", re.I)
        self.require_context = {e: re.compile(r"\b(" + "|".join(re.escape(w) for w in ctx.get(e, [])) + r")\b", re.I)
                                for e, v in cfg["entities"].items() if v.get("require_context")}
        self.headers = {e: re.compile(p, re.I) for e, p in cfg.get("table_headers", {}).items()}
        self.models = dict(cfg.get("nlp_models") or {"en": "en_core_web_md", "de": "de_core_news_md"})
        self.engine = _engine(tuple(sorted(self.models.items())), tuple(self.person_ctx), tuple(self.phone_ctx))
        self.fingerprint = hashlib.sha256(repr(sorted(cfg.items(), key=str)).encode()).hexdigest()[:12]

    def describe(self) -> str:
        import importlib.metadata as md
        return (f"presidio-analyzer {md.version('presidio-analyzer')}, spaCy {md.version('spacy')} "
                f"({', '.join(self.models.values())}), config {self.fingerprint}")

    # -- free text -----------------------------------------------------------------------------------
    def analyze_pages(self, pages: list[str]) -> tuple[list[Finding], str]:
        """Findings over all pages, plus the dominant language."""
        findings, langs = [], {}
        for no, text in enumerate(pages, start=1):
            if not text.strip():
                continue
            lang = detect_language(text)
            langs[lang] = langs.get(lang, 0) + len(text)
            for off in range(0, len(text), MAX_CHUNK):
                chunk = text[off:off + MAX_CHUNK]
                for f in self._analyze(chunk, lang, page=no):
                    f.start += off
                    f.end += off
                    findings.append(f)
        dominant = max(langs, key=langs.get) if langs else "unknown"
        return findings, dominant

    def _analyze(self, text: str, lang: str, page: int) -> list[Finding]:
        analyzer_lang = lang if lang in LANGS else "en"  # short text of unknown language: English model
        entities = [e for e in self.thresholds if e != "EMPLOYEE_ID"]
        use_ner = lang != "other" and self._ctx_re.search(text) is not None
        if not use_ner:
            entities = [e for e in entities if e != "PERSON"]
        artifacts = None if use_ner else _light_artifacts(self.engine, text, analyzer_lang)
        results = self.engine.analyze(text=text, language=analyzer_lang, entities=entities, nlp_artifacts=artifacts,
                                      score_threshold=min(self.thresholds.values()))
        out = []
        for r in results:
            if r.score < self.thresholds.get(r.entity_type, 1.01):
                continue
            value = text[r.start:r.end]
            if r.entity_type == "PERSON" and (not NAME_SHAPE.match(value.strip()) or self.org_names.fullmatch(value.strip())):
                continue
            need = self.require_context.get(r.entity_type)
            after = text[r.end:r.end + 40] if r.entity_type == "PERSON" else ""
            if need and not (need.search(text[max(0, r.start - 60):r.start]) or need.search(after)):
                continue
            category = self._category(r.entity_type, value, text, r.start, r.end)
            rec = (r.recognition_metadata or {}).get("recognizer_name", "")
            out.append(Finding(r.entity_type, r.start, r.end, page, round(float(r.score), 3), rec, category, value))
        return self._attach_to_persons(_drop_overlaps(out))

    def _category(self, entity: str, value: str, text: str, start: int, end: int) -> str:
        """E-mail: a role mailbox (service.svc@, TechnicalService@) is an organisation contact, a named mailbox
        (first.last@) is personal whatever the domain, a single word is personal unless at a listed domain. Phone: an organisation contact when a listed organisation is close by; a number
        right after a person's name is reclassified as personal afterwards (see _attach_to_persons)."""
        if entity == "EMAIL_ADDRESS":
            local, _, domain = value.lower().partition("@")
            parts = [p for p in re.split(r"[._-]+", local) if p]
            if any(role in p for p in parts for role in self.role_mailboxes):
                return "organisation"                                   # service.svc@, TechnicalService@
            if len(parts) >= 2 and all(p.isalpha() and len(p) > 1 for p in parts):
                return "personal"                                       # first.last@, at any domain
            org_domain = any(domain == d or domain.endswith("." + d) for d in self.org_domains)
            return "organisation" if org_domain else "personal"         # port@vendor vs. otto@example.org
        if entity == "PHONE_NUMBER":
            window = text[max(0, start - self.org_window):end + self.org_window]
            if self.org_names.search(window) or any(d in window.lower() for d in self.org_domains):
                return "organisation"
        return "personal"

    @staticmethod
    def _attach_to_persons(findings: list[Finding], distance: int = 80) -> list[Finding]:
        """A phone number that follows a person's name within `distance` characters is that person's."""
        persons = [f for f in findings if f.entity == "PERSON" and f.category == "personal"]
        for f in findings:
            if f.entity == "PHONE_NUMBER" and f.category == "organisation" and any(
                    0 <= f.start - p.end <= distance for p in persons):
                f.category = "personal"
        return findings

    # -- tables --------------------------------------------------------------------------------------
    def header_entity(self, header: str) -> str | None:
        h = (header or "").strip()
        return next((e for e, rx in self.headers.items() if rx.match(h)), None)

    def analyze_table(self, rows: list[list[str]], declared: dict[str, str], page: int = 1) -> list[Finding]:
        """Personal data in a table: columns declared in the catalog, or recognised by their header.
        The header is the first row with a recognised or declared column name. Offsets are row numbers."""
        out = []
        for h, header in enumerate(rows):
            cols = {}
            for c, name in enumerate(header):
                name = (name or "").strip()
                entity = declared.get(name) or self.header_entity(name)
                if entity:
                    cols[c] = (entity, "declared_column" if name in declared else "table_header")
            if not cols:
                continue
            for r, row in enumerate(rows[h + 1:], start=h + 2):
                for c, (entity, how) in cols.items():
                    v = (row[c] if c < len(row) else "") or ""
                    if str(v).strip():
                        out.append(Finding(entity, r, r, page, 1.0, how, "personal", str(v).strip()))
            break
        return out


def _drop_overlaps(findings: list[Finding]) -> list[Finding]:
    """Keep the highest-scoring finding where spans overlap (e.g. a phone number inside an IBAN)."""
    kept: list[Finding] = []
    for f in sorted(findings, key=lambda f: (-f.score, f.start)):
        if all(f.end <= k.start or f.start >= k.end for k in kept):
            kept.append(f)
    return sorted(kept, key=lambda f: f.start)


@lru_cache(maxsize=4)
def _engine(models: tuple, person_ctx: tuple, phone_ctx: tuple):
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.context_aware_enhancers import LemmaContextAwareEnhancer
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_analyzer.predefined_recognizers import (CreditCardRecognizer, EmailRecognizer, IbanRecognizer,
                                                          PhoneRecognizer, SpacyRecognizer)
    conf = {"nlp_engine_name": "spacy",
            "models": [{"lang_code": k, "model_name": v} for k, v in models],
            "ner_model_configuration": {
                "model_to_presidio_entity_mapping": {"PER": "PERSON", "PERSON": "PERSON"},
                # NER alone scores 0.34 (0.85 x 0.4), below the 0.6 threshold; a context word adds 0.35
                "low_score_entity_names": ["PERSON"], "low_confidence_score_multiplier": 0.4,
                "labels_to_ignore": []}}
    nlp = NlpEngineProvider(nlp_configuration=conf).create_engine()
    registry = RecognizerRegistry(supported_languages=list(LANGS))
    for lang in LANGS:
        registry.add_recognizer(EmailRecognizer(supported_language=lang))
        registry.add_recognizer(IbanRecognizer(supported_language=lang))
        registry.add_recognizer(CreditCardRecognizer(supported_language=lang))
        registry.add_recognizer(PhoneRecognizer(supported_language=lang, context=list(phone_ctx),
                                                supported_regions=("DE", "AT", "CH", "GB", "US", "FR", "IT")))
        registry.add_recognizer(SpacyRecognizer(supported_language=lang, supported_entities=["PERSON"],
                                                context=list(person_ctx)))
    # context counts 5 tokens before a finding and, for job titles after names, 3 tokens after it
    enhancer = LemmaContextAwareEnhancer(context_similarity_factor=0.35, min_score_with_context_similarity=0.4,
                                         context_prefix_count=5, context_suffix_count=3)
    return AnalyzerEngine(nlp_engine=nlp, registry=registry, supported_languages=list(LANGS),
                          context_aware_enhancer=enhancer)


@lru_cache(maxsize=2)
def _blank(lang: str):
    import spacy
    return spacy.blank(lang)


def _light_artifacts(engine, text: str, lang: str):
    """Tokens and lower-cased lemmas from spaCy's tokenizer only (no tagger, no NER): enough for the
    pattern recognizers and their context words, at a fraction of the cost."""
    from presidio_analyzer.nlp_engine import NlpArtifacts
    doc = _blank(lang)(text)
    return NlpArtifacts(entities=[], tokens=doc, tokens_indices=[t.idx for t in doc],
                        lemmas=[t.text.lower() for t in doc], nlp_engine=engine.nlp_engine, language=lang)


def redact(text: str, findings: list[Finding]) -> str:
    """Replace each personal finding with its entity type, e.g. <PERSON>. Organisation contacts stay."""
    out, pos = [], 0
    for f in sorted((f for f in findings if f.category == "personal"), key=lambda f: f.start):
        if f.start < pos:
            continue
        out.append(text[pos:f.start])
        out.append(f"<{f.entity}>")
        pos = f.end
    out.append(text[pos:])
    return "".join(out)
