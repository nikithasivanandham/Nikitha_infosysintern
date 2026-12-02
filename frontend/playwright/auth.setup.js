import { test, expect } from "@playwright/test";
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import { authFile, outputDirectory } from "../playwright.config.js";

test("administrator can sign in through the UI", async ({ page }) => {
  const username = process.env.AOCE_ACCEPTANCE_ADMIN_USERNAME;
  const password = process.env.AOCE_ACCEPTANCE_ADMIN_PASSWORD;
  if (!username || !password) {
    throw new Error("Set AOCE_ACCEPTANCE_ADMIN_USERNAME and AOCE_ACCEPTANCE_ADMIN_PASSWORD.");
  }

  await page.goto("/login");
  await expect(page.getByRole("heading", { name: "Sign In" })).toBeVisible();
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText("Live Operations Overview")).toBeVisible();

  const token = await page.evaluate(() =>
    sessionStorage.getItem("airport-access-token"),
  );
  if (!token) throw new Error("The UI login completed without storing its session token.");
  mkdirSync(path.dirname(authFile), { recursive: true });
  mkdirSync(path.join(outputDirectory, "screenshots"), { recursive: true });
  writeFileSync(authFile, JSON.stringify({ token }), { mode: 0o600 });
  await page.screenshot({
    path: path.join(outputDirectory, "screenshots", "admin-dashboard.png"),
    fullPage: true,
  });
});
