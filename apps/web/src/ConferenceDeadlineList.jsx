import { useEffect, useState } from "react";
import { deadlineCountdown, formatDeadlineDate } from "./deadline-time.js";

export default function ConferenceDeadlineList({ items, timeZone }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const tick = () => {
      if (!document.hidden) setNow(Date.now());
    };
    const interval = window.setInterval(tick, 1000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", tick);
    };
  }, []);

  return <div className="deadline-list">
    {items.map((item) => (
      <a key={item.id} className="deadline-row" href={item.link} target="_blank" rel="noreferrer">
        <span className="deadline-name">
          <strong>{item.title} {item.year}</strong>
          <small>{item.place || item.date || "Location not announced"}</small>
        </span>
        <span className="deadline-date" title={`Time zone: ${timeZone}`}>
          <strong className="deadline-countdown" aria-live="off">{deadlineCountdown(item.deadline, now)}</strong>
          <small>{formatDeadlineDate(item.deadline, timeZone)}</small>
        </span>
        <span className={`deadline-confidence ${item.confidence === "predicted" ? "predicted" : ""}`}>
          {item.confidence === "predicted" ? "Estimated · official date pending" : "Listed date"}
        </span>
      </a>
    ))}
  </div>;
}
