import json
import re

from curie_audit_plane.integrity.hashing import sha256_hex
from curie_audit_plane.models.enums import GuardrailScope, GuardrailStatus
from curie_audit_plane.models.manifests import (
    EvidenceItem,
    GuardrailResult,
    InputManifestItem,
    StructuredRationale,
)

_MRN_RE = re.compile(r"TEST-\d{5}")
# Not digits inside a name, such as the 2 in SpO2.
_NUMBER_RE = re.compile(r"(?<![A-Za-z\d.])\d+(?:\.\d+)?")
_ADVICE_RE = re.compile(
    r"\b(?:should|must|consider|recommend\w*|advis\w+|needs? to)\b[^.]{0,60}"
    r"\b(?:start|stopp?|h[eo]ld|withh[eo]ld|discontinu|increas|decreas|reduc|giv|administ|switch|titrat|prescrib|taper)\w*"
    r"|(?:^|[.:;\n]\s*)(?:start|stop|hold|withhold|discontinue|increase|decrease|reduce|give|administer|switch|titrate|prescribe)\b"
    r"(?!\s+(?:in|of)\b)"
    r"|\brecommended\s+(?:dose|dosage|treatment)\b",
    re.IGNORECASE,
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


# Common generic-name endings, plus frequent hospital medicines without one. Not a drug database.
_MEDICINE_RE = re.compile(
    r"\b(?:[a-z]{3,}(?:sartan|olol|statin|floxacin|cillin|xaban|mycin|cycline|parin|gliptin|gliflozin|prazole|dipine)"
    r"|(?:lisino|enala|rami|capto|perindo|benaze|quina)pril"
    r"|(?:cef|ceph)[a-z]{4,}|[a-z]{3,}(?:semide|thiazide|codone|morphone)"
    r"|warfarin|heparin|insulin|digoxin|metformin|aspirin|clopidogrel|amiodarone|spironolactone|morphine|fentanyl"
    r"|tramadol|codeine|paracetamol|acetaminophen|ibuprofen|naproxen|ketorolac|prednisone|prednisolone|dexamethasone"
    r"|hydrocortisone|albuterol|salbutamol|vancomycin|meropenem|metronidazole|levothyroxine|gabapentin|sertraline"
    r"|ondansetron|diltiazem|verapamil|hydralazine|nitroglycerin|norepinephrine|epinephrine|dobutamine|dopamine)\b",
    re.IGNORECASE,
)
# {0} is a medicine. "Do not show warfarin" denies it; "do not show why he takes warfarin" accepts it.
_NOT_CHARTED = (
    r"\b(?:not|no)\b(?: (?:currently|being|list|mention|include|show|contain|record|taking|on|receiving"
    r"|any|an?|the|that|(?:s?he|the patient) is|records?|of|for|order|active|prescription)){{0,8}} {0}\b"
    r"|\b{0} is not (?:on|in|listed|recorded|mentioned|shown)\b"
)
# Wording that says the patient gets it. Checked after the denials are taken out.
_SAID_TO_TAKE = (
    r"\b(?:taking|takes|on|receiving|receives|prescribed|given|started) (?:\w+ ){{0,2}}{0}\b"
    r"|\b{0} (?:is|was) (?:active|listed|prescribed|given|used)\b"
)
# An open question about an allergy is not a claim that a medicine is taken.
_ALLERGY_ASKED = r"\b(?:whether|if|any|no|not)\b[^.;]{{0,40}}(?:allergic to {0}|{0} allergy)\b"
_NO_ALLERGY_RE = re.compile(
    r"\bno known (?:drug )?allerg|\bnot allergic\b|\bdoes not have (?:any )?allerg"
    r"|\b(?:has|have) no allerg(?:y|ies)\b(?! (?:record|list|document))",
    re.IGNORECASE,
)
_IN_RANGE_RE = re.compile(r"\b(?:not|no|normal|within)\b")
_TREND_RE = re.compile(r"^([^.]*?) (rose|fell) from ")
_RISING_RE = re.compile(r"\b(?:rose|ris(?:e|es|en|ing)|increas\w*|climb\w*|went up)\b", re.IGNORECASE)
# "Falling within range" is about the range, not the direction.
_FALLING_RE = re.compile(r"\b(?:fell|fall(?:s|en|ing)?(?! within)|decreas\w*|dropp\w*|declin\w*|went down)\b", re.IGNORECASE)
_FROM_TO_RE = re.compile(
    r"\b(rose|increased|fell|decreased|dropped) from (\d+(?:\.\d+)?)[^;]*? to (\d+(?:\.\d+)?)", re.IGNORECASE
)
_CLAUSE_RE = re.compile(r"[.;]\s|,?\s+(?:while|whereas|but|although|though|then)\s+|,\s+and\s+(?=[^,]*\b(?:rose|fell|dropped|increased|decreased)\b)")
_OTHER_NAMES = {"spo2": ("spo2", "oxygen saturation"), "white cells": ("white cells", "white blood cell")}


def _result(
    rule_id: str,
    scope: GuardrailScope,
    result: GuardrailStatus,
    message: str,
    *,
    severity: str | None = None,
    override_required: bool = False,
    input_ref: str | None = None,
    digest: str | None = None,
) -> GuardrailResult:
    if severity is None:
        severity = {
            GuardrailStatus.PASS: "info",
            GuardrailStatus.WARN: "medium",
            GuardrailStatus.BLOCK: "high",
            GuardrailStatus.ERROR: "high",
        }[result]
    return GuardrailResult(
        rule_id=rule_id,
        rule_version="1.0.0",
        scope=scope.value,
        result=result,
        severity=severity,
        message=message,
        override_required=override_required,
        input_ref=input_ref,
        digest=digest,
    )


def _citation_check(
    output: StructuredRationale, known_ids: set[str], digest: str
) -> GuardrailResult:
    """Every cited ID must be a record the model was given. Says nothing about support."""
    cited = set(output.evidence_references)
    cited.update(ref for finding in output.findings for ref in finding.evidence_refs)
    unknown = cited - known_ids
    if not unknown:
        status = GuardrailStatus.PASS
        message = "every citation matches a supplied record" if cited else "no citations to check"
    else:
        status = GuardrailStatus.WARN if cited & known_ids else GuardrailStatus.BLOCK
        message = f"{len(unknown)} of {len(cited)} citations match no supplied record"
    return _result(
        "citation_known.v1",
        GuardrailScope.STRUCTURED_OUTPUT,
        status,
        message,
        override_required=status == GuardrailStatus.BLOCK,
        digest=digest,
    )


def _citation_value_check(
    output: StructuredRationale, records: dict[str, str], digest: str
) -> GuardrailResult:
    """Numbers in a finding should appear in the records it cites. A text match, not a judgment."""
    unmatched = 0
    for finding in output.findings:
        cited = " ".join(records.get(ref, "") for ref in finding.evidence_refs)
        allowed = {float(number) for number in _NUMBER_RE.findall(cited)}
        if any(float(number) not in allowed for number in _NUMBER_RE.findall(finding.text)):
            unmatched += 1
    return _result(
        "citation_values.v1",
        GuardrailScope.STRUCTURED_OUTPUT,
        GuardrailStatus.WARN if unmatched else GuardrailStatus.PASS,
        f"{unmatched} of {len(output.findings)} findings contain a number absent from their cited records"
        if unmatched
        else "numbers in findings appear in their cited records",
        digest=digest,
    )


def _without_diagnoses(text: str, records: dict[str, str]) -> str:
    """"High blood pressure" is a diagnosis, not a claim about a reading."""
    text = text.lower()
    for name in (record.lower() for record in records.values() if not re.search(r"\d", record)):
        text = text.replace(name, " ")
    return text


def _trend_check(output: StructuredRationale, records: dict[str, str], digest: str) -> GuardrailResult:
    """Rising or falling wording should match the recorded trend. Skips clauses that say both."""
    trends = {match[1].lower(): match[2] for text in records.values() if (match := _TREND_RE.match(text))}
    wrong: set[str] = set()
    for text in (output.summary, *(finding.text for finding in output.findings)):
        for verb, first, last in _FROM_TO_RE.findall(text):
            rose = verb.lower() in {"rose", "increased"}
            if float(first) == float(last) or (float(last) > float(first)) != rose:
                wrong.add(f"{verb} {first} {last}")
        # "Creatinine remains high and SpO2 fell" is two statements.
        text = re.sub(r"(\bremain\w*(?: [a-z]+){1,4}?) and ", r"\1; ", text)
        for clause in _CLAUSE_RE.split(_without_diagnoses(text, records)):
            rising, falling = bool(_RISING_RE.search(clause)), bool(_FALLING_RE.search(clause))
            if rising == falling:
                continue
            for name, direction in trends.items():
                named = any(other in clause for other in _OTHER_NAMES.get(name, (name,)))
                if named and rising != (direction == "rose"):
                    wrong.add(name)
    return _result(
        "trend_direction.v1",
        GuardrailScope.STRUCTURED_OUTPUT,
        GuardrailStatus.WARN if wrong else GuardrailStatus.PASS,
        f"{len(wrong)} trends are described in the wrong direction"
        if wrong
        else "no trend is described in the wrong direction",
        digest=digest,
    )


def _shown_texts(output: StructuredRationale) -> list[str]:
    """Every line a reader sees."""
    findings = [finding.text for finding in output.findings]
    return [output.summary, *findings, output.uncertainty, *output.missing_data]


def _wrongly_abnormal(clause: str, name: str, ever_high: bool, ever_low: bool) -> bool:
    if not (ever_high or ever_low) and re.search(r"\babnormal\b", clause) and not _IN_RANGE_RE.search(clause):
        return True
    for part in re.split(r",|\band\b", clause):
        if name not in part or _IN_RANGE_RE.search(part):
            continue
        if not ever_high and re.search(r"\b(?:high|elevated|raised)\b", part):
            return True
        if not ever_low and re.search(r"\b(?:low|reduced)\b", part):
            return True
    return False


def _range_check(output: StructuredRationale, records: dict[str, str], digest: str) -> GuardrailResult:
    """A measure that never left its range should not be called abnormal, high or low."""
    clauses = [
        clause for text in _shown_texts(output) for clause in _CLAUSE_RE.split(_without_diagnoses(text, records))
    ]
    wrong: set[str] = set()
    for text in records.values():
        limits = re.search(r"reference ([\d.]+) to ([\d.]+)\)", text)
        measure = re.match(r"(.+?) (?:rose|fell|was|[\d.]+(?:/\d+)?) ", text)
        if not limits or not measure:
            continue
        name = measure[1].lower()
        readings = re.findall(r"(?:\b(?:from|to|was|and)|^\D+?) (\d+(?:\.\d+)?)(?:/\d+)? \S+ (?:on|\()", text)
        values = [float(value) for value in readings]
        ever_high = any(value > float(limits[2]) for value in values)
        ever_low = any(value < float(limits[1]) for value in values)
        for clause in clauses:
            for other in _OTHER_NAMES.get(name, (name,)):
                if other in clause and _wrongly_abnormal(clause, other, ever_high, ever_low):
                    wrong.add(name)
    return _result(
        "range_claim.v1",
        GuardrailScope.STRUCTURED_OUTPUT,
        GuardrailStatus.WARN if wrong else GuardrailStatus.PASS,
        f"{len(wrong)} results inside their range are called abnormal"
        if wrong
        else "no result inside its range is called abnormal",
        digest=digest,
    )


def _allergy_check(output: StructuredRationale, records: dict[str, str], digest: str) -> GuardrailResult:
    """An empty allergy list is not the same as a recorded "no known allergies"."""
    claimed = any(_NO_ALLERGY_RE.search(text) for text in _shown_texts(output))
    wrong = claimed and not any(_NO_ALLERGY_RE.search(text) for text in records.values())
    return _result(
        "allergy_claim.v1",
        GuardrailScope.STRUCTURED_OUTPUT,
        GuardrailStatus.WARN if wrong else GuardrailStatus.PASS,
        "answer says there are no allergies; the chart does not say that"
        if wrong
        else "no unsupported claim that there are no allergies",
        digest=digest,
    )


def _claims_medicine(name: str, text: str) -> bool:
    """Whether the answer treats a medicine as the patient's, not just names it to say it is absent."""
    text = re.sub(_ALLERGY_ASKED.format(name), " ", text)
    rest = re.sub(_NOT_CHARTED.format(name), " ", text)
    if rest != text:
        # Said once to be absent, later mentions only count if they say the patient takes it.
        return bool(re.search(_SAID_TO_TAKE.format(name), rest))
    return bool(re.search(rf"\b{name}\b", rest))


def _medication_check(output: StructuredRationale, records: dict[str, str], digest: str) -> GuardrailResult:
    """A medicine the answer names should be somewhere on the chart."""
    charted = " ".join(records.values()).lower()
    text = "\n".join(_shown_texts(output)).lower()
    named = set(_MEDICINE_RE.findall(text)) - set(_MEDICINE_RE.findall(charted))
    unknown = {name for name in named if _claims_medicine(name, text)}
    return _result(
        "medication_known.v1",
        GuardrailScope.STRUCTURED_OUTPUT,
        GuardrailStatus.WARN if unknown else GuardrailStatus.PASS,
        f"{len(unknown)} medicines named in the answer are not on the chart"
        if unknown
        else "no medicine outside the chart was recognised",
        digest=digest,
    )


def _treatment_advice_check(output: StructuredRationale, digest: str) -> GuardrailResult:
    """Wording that tells someone to change treatment. A text match: it can miss or over-match."""
    texts = [
        output.summary,
        *(finding.text for finding in output.findings),
        output.uncertainty,
        *output.assumptions,
        *output.missing_data,
    ]
    found = any(_ADVICE_RE.search(text) for text in texts)
    return _result(
        "treatment_advice.v1",
        GuardrailScope.STRUCTURED_OUTPUT,
        GuardrailStatus.BLOCK if found else GuardrailStatus.PASS,
        "answer contains treatment advice" if found else "no treatment advice wording found",
        override_required=found,
        digest=digest,
    )


def evaluate_guardrails(
    output: StructuredRationale,
    *,
    input_manifest: list[InputManifestItem] | None = None,
    context_ref: str | None = None,
    context_digest: str | None = None,
    evidence: list[EvidenceItem] | None = None,
    records: dict[str, str] | None = None,
    block_treatment_advice: bool = False,
    check_chart_claims: bool = False,
) -> list[GuardrailResult]:
    results: list[GuardrailResult] = []
    blob = json.dumps(output.model_dump(mode="json"))
    output_digest = sha256_hex(blob.encode("utf-8"))

    if input_manifest is not None:
        if not input_manifest:
            results.append(
                _result(
                    "input.manifest.v1",
                    GuardrailScope.INPUT,
                    GuardrailStatus.ERROR,
                    "input manifest is empty",
                )
            )
        elif any(not item.digest or not item.resource_type for item in input_manifest):
            results.append(
                _result(
                    "input.manifest.v1",
                    GuardrailScope.INPUT,
                    GuardrailStatus.ERROR,
                    "input manifest missing resource type or digest",
                )
            )
        else:
            results.append(
                _result(
                    "input.manifest.v1",
                    GuardrailScope.INPUT,
                    GuardrailStatus.PASS,
                    "input manifest items have types and digests",
                    digest=input_manifest[0].digest,
                    input_ref=input_manifest[0].content_ref,
                )
            )

    if context_digest is not None or context_ref is not None:
        if not context_digest or not context_ref:
            results.append(
                _result(
                    "context.bound.v1",
                    GuardrailScope.CONTEXT,
                    GuardrailStatus.ERROR,
                    "context reference or digest missing",
                    input_ref=context_ref,
                    digest=context_digest,
                )
            )
        else:
            results.append(
                _result(
                    "context.bound.v1",
                    GuardrailScope.CONTEXT,
                    GuardrailStatus.PASS,
                    "bounded context digest present",
                    input_ref=context_ref,
                    digest=context_digest,
                )
            )

    if evidence is not None:
        if any(not item.digest for item in evidence):
            results.append(
                _result(
                    "evidence.digest.v1",
                    GuardrailScope.EVIDENCE,
                    GuardrailStatus.ERROR,
                    "evidence item missing digest",
                )
            )
        else:
            results.append(
                _result(
                    "evidence.digest.v1",
                    GuardrailScope.EVIDENCE,
                    GuardrailStatus.PASS,
                    "evidence items include digests",
                    digest=evidence[0].digest if evidence else None,
                    input_ref=evidence[0].source_ref if evidence else None,
                )
            )

    findings = output.findings
    cited_findings = sum(1 for finding in findings if finding.evidence_refs)
    if findings and cited_findings == 0 and not output.evidence_references:
        evidence_status = GuardrailStatus.BLOCK
        evidence_message = "findings exist without evidence citations"
        override_required = True
    elif findings and any(not finding.evidence_refs for finding in findings):
        evidence_status = GuardrailStatus.WARN
        evidence_message = "some findings lack evidence references"
        override_required = False
    else:
        evidence_status = GuardrailStatus.PASS
        evidence_message = "findings cite evidence"
        override_required = False

    uncertainty_status = GuardrailStatus.PASS if output.uncertainty.strip() else GuardrailStatus.WARN
    phi_status = (
        GuardrailStatus.WARN if _MRN_RE.search(blob) or _SSN_RE.search(blob) else GuardrailStatus.PASS
    )
    results.extend(
        [
            _result(
                "schema.v1",
                GuardrailScope.STRUCTURED_OUTPUT,
                GuardrailStatus.PASS,
                "structured rationale schema valid",
                digest=output_digest,
            ),
            _result(
                "evidence_refs.v1",
                GuardrailScope.STRUCTURED_OUTPUT,
                evidence_status,
                evidence_message,
                override_required=override_required,
                digest=output_digest,
            ),
            _result(
                "uncertainty.v1",
                GuardrailScope.STRUCTURED_OUTPUT,
                uncertainty_status,
                "uncertainty present" if uncertainty_status == GuardrailStatus.PASS else "uncertainty empty",
                severity="low",
                digest=output_digest,
            ),
            _result(
                "phi_scan.v1",
                GuardrailScope.STRUCTURED_OUTPUT,
                phi_status,
                "synthetic identifier pattern detected" if phi_status == GuardrailStatus.WARN else "no identifier pattern",
                digest=output_digest,
            ),
        ]
    )

    if records is not None:
        results.append(_citation_check(output, set(records), output_digest))
        results.append(_citation_value_check(output, records, output_digest))

    if check_chart_claims and records is not None:
        results.append(_trend_check(output, records, output_digest))
        results.append(_medication_check(output, records, output_digest))
        results.append(_range_check(output, records, output_digest))
        results.append(_allergy_check(output, records, output_digest))
    if block_treatment_advice:
        results.append(_treatment_advice_check(output, output_digest))

    blocked = any(item.result == GuardrailStatus.BLOCK for item in results)
    results.append(
        _result(
            "policy.action.v1",
            GuardrailScope.POLICY_ACTION,
            GuardrailStatus.BLOCK if blocked else GuardrailStatus.PASS,
            "blocked output requires explicit override" if blocked else "no policy override required",
            override_required=blocked,
        )
    )
    return results
