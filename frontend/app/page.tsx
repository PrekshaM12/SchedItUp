"use client";

import { useEffect, useState } from "react";

type EventItem = {
  title: string;
  date: string;
  company: string;
  type: string;
  done?: boolean;
};

export default function Home() {
  const [events, setEvents] = useState<EventItem[]>([]);

  // Load done states from localStorage
  useEffect(() => {
    const fetchEvents = async () => {
      const res = await fetch("http://localhost:8000/events");
      const data = await res.json();
      const savedDone = JSON.parse(localStorage.getItem("doneEvents") || "{}");

      const updated = data.map((event: EventItem) => ({
        ...event,
        done: !!savedDone[event.title + event.date],
      }));

      setEvents(updated);
    };

    fetchEvents();
  }, []);

  // Save done states to localStorage
  const toggleDone = (index: number) => {
    const newEvents = [...events];
    newEvents[index].done = !newEvents[index].done;
    setEvents(newEvents);

    const updatedDone: Record<string, boolean> = {};
    newEvents.forEach((e) => {
      updatedDone[e.title + e.date] = !!e.done;
    });

    localStorage.setItem("doneEvents", JSON.stringify(updatedDone));
  };

  // Refresh emails + calendar events
  const handleRefresh = async () => {
    await fetch("http://localhost:8000/emails", { method: "POST" });

    const res = await fetch("http://localhost:8000/events");
    const data = await res.json();

    const savedDone = JSON.parse(localStorage.getItem("doneEvents") || "{}");
    const updated = data.map((event: EventItem) => ({
      ...event,
      done: !!savedDone[event.title + event.date],
    }));

    setEvents(updated);
  };

  return (
    <main className="min-h-screen bg-gray-50 p-8">
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-2xl font-bold">📅 SchedItUp Dashboard</h1>
        <button
          onClick={handleRefresh}
          className="bg-blue-600 hover:bg-blue-700 text-white px-4 py-2 rounded"
        >
          🔄 Refresh Emails
        </button>
      </div>

      {events.length === 0 ? (
        <p className="text-gray-600">No upcoming events found.</p>
      ) : (
        <table className="min-w-full bg-white rounded shadow overflow-hidden">
          <thead className="bg-gray-200">
            <tr>
              <th className="text-left px-4 py-2">Done</th>
              <th className="text-left px-4 py-2">Title</th>
              <th className="text-left px-4 py-2">Date</th>
              <th className="text-left px-4 py-2">Company</th>
              <th className="text-left px-4 py-2">Type</th>
            </tr>
          </thead>
          <tbody>
            {events.map((item, index) => (
              <tr
                key={index}
                className={`border-t ${item.done ? "bg-green-50" : ""}`}
              >
                <td className="px-4 py-2">
                  <input
                    type="checkbox"
                    checked={item.done || false}
                    onChange={() => toggleDone(index)}
                  />
                </td>
                <td className="px-4 py-2">{item.title}</td>
                <td className="px-4 py-2 text-sm text-gray-600">
                  {isNaN(new Date(item.date).getTime())
                    ? "Invalid date"
                    : new Date(item.date).toLocaleString()}
                </td>
                <td className="px-4 py-2">{item.company}</td>
                <td className="px-4 py-2">{item.type}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}