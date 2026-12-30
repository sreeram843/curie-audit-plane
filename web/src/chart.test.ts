import { describe, expect, it } from "vitest";
import { cited, patientById, patients } from "./chart";

const elena = patientById("elena-marsh")!;

describe("chart data", () => {
  it("reads the three patients from the shared fixture", () => {
    expect(patients.map((p) => p.name)).toEqual(["Elena Marsh", "Tomas Reyes", "Ruth Okafor"]);
    expect(elena).toMatchObject({ age: 67, mrn: "SYN-20417", bed: "4B", problem: "Pneumonia", allergy: "Sulfonamides" });
    expect(patientById("nobody")).toBeUndefined();
  });

  it("groups readings and marks the latest against its usual range", () => {
    const heart = elena.vitals.find((s) => s.id === "em-hr")!;
    expect(heart.readings).toHaveLength(7);
    expect(heart.latest.shown).toBe("110");
    expect(heart.level).toBe("High");
    expect(elena.vitals.find((s) => s.id === "em-bp")!.latest.shown).toBe("106/62");
    expect(elena.vitals.find((s) => s.id === "em-temp")!.level).toBeNull();
    expect(elena.labs.find((s) => s.id === "em-creat")!.previous?.shown).toBe("0.9");
  });

  it("names a cited record, and refuses to name an unknown one", () => {
    expect(cited(elena, "em-hr")).toBe("Heart rate, 7 readings");
    expect(cited(elena, "em-lactate")).toBe("Lactate 2.6, 06:10");
    expect(cited(elena, "em-med-4")).toBe("Metformin");
    expect(cited(elena, "em-note-1")).toBe("Day team note, 07:50");
    expect(cited(elena, "made-up")).toBeNull();
  });
});
