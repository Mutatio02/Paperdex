import { readStoredValue } from "./brand-storage.js";

const preferenceKey = "paperdex.deadline-time-zone";

export function validTimeZone(value) {
  if (typeof value !== "string" || !value) return false;
  try {
    new Intl.DateTimeFormat("en", { timeZone: value }).format(0);
    return true;
  } catch {
    return false;
  }
}

export function localTimeZone() {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return validTimeZone(zone) ? zone : "UTC";
}

export function loadDeadlineTimeZone() {
  try {
    const value = readStoredValue(localStorage, preferenceKey, ["bridgeai.deadline-time-zone"]);
    return value === "auto" || validTimeZone(value) ? value : "auto";
  } catch {
    return "auto";
  }
}

export function saveDeadlineTimeZone(value) {
  if (value !== "auto" && !validTimeZone(value)) return;
  try { localStorage.setItem(preferenceKey, value); } catch { /* Settings may be blocked. */ }
}

export function deadlineTimeZones() {
  const zones = typeof Intl.supportedValuesOf === "function"
    ? Intl.supportedValuesOf("timeZone")
    : ["America/Los_Angeles", "America/New_York", "Asia/Kolkata", "Asia/Shanghai",
       "Asia/Singapore", "Asia/Tokyo", "Australia/Sydney", "Europe/Berlin", "Europe/London"];
  return [...new Set(["UTC", "Asia/Seoul", localTimeZone(), ...zones])].sort();
}

export function formatDeadlineDate(value, timeZone) {
  const date = new Date(value);
  if (!value || !Number.isFinite(date.getTime())) return "Date unavailable";
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short",
  }).formatToParts(date);
  const get = (type) => parts.find((part) => part.type === type)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")} ${get("timeZoneName")}`;
}

export function deadlineCountdown(value, now) {
  const end = value ? new Date(value).getTime() : NaN;
  if (!Number.isFinite(end)) return "Date unavailable";
  if (end <= now) return "Deadline passed";
  const seconds = Math.ceil((end - now) / 1000);
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds % 86400 / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  const remaining = seconds % 60;
  const pad = (number) => String(number).padStart(2, "0");
  return `${days}d ${pad(hours)}:${pad(minutes)}:${pad(remaining)}`;
}
