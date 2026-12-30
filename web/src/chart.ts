import fixture from "@fixtures/patients.json";

// The same file the audit service reads, so a chart and an answer cannot drift apart.

type Quantity = { value: number; unit: string };
type Measured = { valueQuantity?: Quantity; referenceRange?: { low?: Quantity; high?: Quantity }[] };
type Resource = Measured & {
  resourceType: string;
  id: string;
  name?: { given: string[]; family: string }[];
  identifier?: { value: string }[];
  gender?: string;
  birthDate?: string;
  period?: { start: string };
  location?: { location: { display: string } }[];
  code?: { text?: string };
  category?: { coding: { code: string }[] }[];
  effectiveDateTime?: string;
  component?: Measured[];
  medicationCodeableConcept?: { text: string };
  dosageInstruction?: { text: string }[];
  type?: { text: string };
  date?: string;
  description?: string;
};

export type Reading = { id: string; at: Date; values: number[]; shown: string };
export type Series = {
  id: string;
  name: string;
  unit: string;
  low: number;
  high: number;
  readings: Reading[];
  latest: Reading;
  previous?: Reading;
  level: "High" | "Low" | null;
};
export type Item = { id: string; name: string; detail: string };
export type Note = Item & { at: Date };
export type Patient = {
  id: string;
  name: string;
  age: number;
  sex: string;
  mrn: string;
  bed: string;
  day: number;
  problem: string;
  problems: Item[];
  allergy: string | null;
  allergyId: string | null;
  stayId: string;
  vitals: Series[];
  labs: Series[];
  medications: Item[];
  notes: Note[];
};

const VITAL_ORDER = ["Heart rate", "Blood pressure", "Respiratory rate", "SpO2", "Temperature"];
const DISPLAY_NAMES: Record<string, string> = { SpO2: "Oxygen saturation" };

/** em-hr-29-0400 -> em-hr. Same rule as series_id in fhir/trends.py. */
export const seriesId = (id: string) => id.replace(/-\d{2}-\d{4}$/, "");

const stamp = (options: Intl.DateTimeFormatOptions) => {
  const format = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", ...options });
  return (at: Date) => format.format(at);
};
export const clock = stamp({ hour: "2-digit", minute: "2-digit" });
export const dayMonth = stamp({ day: "numeric", month: "short" });

export function levelOf(series: Pick<Series, "low" | "high">, value: number): Series["level"] {
  if (value > series.high) return "High";
  return value < series.low ? "Low" : null;
}

function toSeries(rows: Resource[]): Series {
  const parts = (row: Resource) => row.component ?? [row];
  const readings = rows
    .map((row) => {
      const values = parts(row).map((part) => part.valueQuantity!.value);
      return { id: row.id, at: new Date(row.effectiveDateTime!), values, shown: values.join("/") };
    })
    .sort((a, b) => a.at.getTime() - b.at.getTime());
  const main = parts(rows[0])[0];
  const name = rows[0].code!.text!;
  const range = { low: main.referenceRange![0].low!.value, high: main.referenceRange![0].high!.value };
  const latest = readings[readings.length - 1];
  return {
    id: seriesId(rows[0].id),
    name: DISPLAY_NAMES[name] ?? name,
    unit: main.valueQuantity!.unit,
    ...range,
    readings,
    latest,
    previous: readings[readings.length - 2],
    level: levelOf(range, latest.values[0]),
  };
}

function toPatient(id: string, resources: Resource[], now: Date): Patient {
  const of = (type: string) => resources.filter((row) => row.resourceType === type);
  const [person] = of("Patient");
  const [stay] = of("Encounter");
  const [allergy] = of("AllergyIntolerance");
  const observations = (category: string) => {
    const groups = new Map<string, Resource[]>();
    for (const row of of("Observation")) {
      if (row.category![0].coding[0].code !== category) continue;
      const key = seriesId(row.id);
      groups.set(key, [...(groups.get(key) ?? []), row]);
    }
    return [...groups.values()];
  };
  const vitalRank = (rows: Resource[]) => VITAL_ORDER.indexOf(rows[0].code!.text!);
  const born = person.birthDate!;
  const today = now.toISOString().slice(0, 10);
  const problems = of("Condition").map((row) => ({ id: row.id, name: row.code!.text!, detail: "" }));
  const admitted = Date.parse(`${stay.period!.start}T00:00:00Z`);
  return {
    id,
    name: `${person.name![0].given.join(" ")} ${person.name![0].family}`,
    age: Number(today.slice(0, 4)) - Number(born.slice(0, 4)) - (today.slice(5) < born.slice(5) ? 1 : 0),
    sex: person.gender === "female" ? "F" : "M",
    mrn: person.identifier![0].value,
    bed: stay.location![0].location.display.replace("Bed ", ""),
    day: Math.floor((now.getTime() - admitted) / 86_400_000) + 1,
    problem: problems[0].name,
    problems,
    allergy: allergy?.code!.text ?? null,
    allergyId: allergy?.id ?? null,
    stayId: stay.id,
    vitals: observations("vital-signs").sort((a, b) => vitalRank(a) - vitalRank(b)).map(toSeries),
    labs: observations("laboratory").map(toSeries),
    medications: of("MedicationRequest").map((row) => ({
      id: row.id,
      name: row.medicationCodeableConcept!.text,
      detail: row.dosageInstruction![0].text,
    })),
    notes: of("DocumentReference").map((row) => ({
      id: row.id,
      name: row.type!.text,
      detail: row.description!,
      at: new Date(row.date!),
    })),
  };
}

type Fixture = { patients: { id: string; bundle: { timestamp: string; entry: { resource: Resource }[] } }[] };

export const patients: Patient[] = (fixture as unknown as Fixture).patients.map(({ id, bundle }) =>
  toPatient(id, bundle.entry.map((entry) => entry.resource), new Date(bundle.timestamp)),
);

export const patientById = (id: string) => patients.find((patient) => patient.id === id);

/** Reader-facing name of a cited record, or null when this chart has no such record. */
export function cited(patient: Patient, id: string): string | null {
  const series = [...patient.vitals, ...patient.labs].find((row) => row.id === id);
  if (series) {
    return series.readings.length > 1
      ? `${series.name}, ${series.readings.length} readings`
      : `${series.name} ${series.latest.shown}, ${clock(series.latest.at)}`;
  }
  const note = patient.notes.find((row) => row.id === id);
  if (note) return `${note.name}, ${clock(note.at)}`;
  if (id === patient.allergyId) return `Allergy: ${patient.allergy}`;
  if (id === patient.stayId) return "This admission";
  if (id === `${id.split("-")[0]}-patient` && patient.stayId.startsWith(id.split("-")[0])) return "Age and sex";
  return [...patient.problems, ...patient.medications].find((row) => row.id === id)?.name ?? null;
}
