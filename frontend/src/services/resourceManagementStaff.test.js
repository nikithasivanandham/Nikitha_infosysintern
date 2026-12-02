import assert from "node:assert/strict";
import test from "node:test";

import {
  getAirportStaffAssessments,
  getResourceStaffName,
  getResourceStaffTask,
  hasLegacyStaffNameSchema,
} from "./resourceManagementStaff.js";

test("staff rows and tasks are scoped to the selected airport", () => {
  const staff = [
    {
      staff_id: "STAFF_A",
      full_name: "Alex Rivera",
      role: "Ground Operations",
      airport_code: "XYZ",
      allocations: [
        { airport_code: "XYZ", task_name: "Ramp coordination" },
        { airport_code: "XYZ", task_name: "Ramp coordination" },
        { airport_code: "ABC", task_name: "Other airport task" },
      ],
    },
    {
      staff_id: "STAFF_B",
      full_name: "Jordan Lee",
      role: "Baggage Operations",
      airport_code: "ABC",
      allocations: [{ airport_code: "ABC", task_name: "Baggage handling" }],
    },
  ];

  const rows = getAirportStaffAssessments(staff, "xyz");
  assert.deepEqual(rows.map((member) => member.staff_id), ["STAFF_A"]);
  assert.equal(getResourceStaffName(rows[0]), "Alex Rivera");
  assert.equal(getResourceStaffTask(rows[0], "XYZ"), "Ramp coordination");
  assert.equal(
    getResourceStaffTask({ role: "Ground Operations", allocations: [] }, "XYZ"),
    "Ground Operations (recorded role; not a current task assignment)",
  );
});

test("legacy assessment names are distinguished from genuinely missing names", () => {
  const legacyStaff = [{ staff_id: "STAFF_A", airport_code: "XYZ" }];
  const currentStaff = [{ staff_id: "STAFF_A", airport_code: "XYZ", full_name: null }];

  assert.equal(hasLegacyStaffNameSchema(legacyStaff, undefined), true);
  assert.equal(getResourceStaffName(legacyStaff[0]), "Reassess to load");
  assert.equal(hasLegacyStaffNameSchema(currentStaff, undefined), true);
  assert.equal(hasLegacyStaffNameSchema(currentStaff, 1), false);
  assert.equal(getResourceStaffName(currentStaff[0]), "Not recorded");
});
