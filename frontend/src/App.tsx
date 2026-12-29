import { useState } from "react";

import { sections } from "./sections";

const [dashboard, ...plannedSections] = sections;

export default function App() {
  const [active, setActive] = useState(dashboard);

  return (
    <div className="layout">
      <aside className="sidebar">
        <p className="brand">CreatorOS</p>
        <nav aria-label="Main">
          {sections.map((section) => (
            <button
              key={section.name}
              type="button"
              aria-current={section === active ? "page" : undefined}
              onClick={() => setActive(section)}
            >
              {section.name}
            </button>
          ))}
        </nav>
      </aside>

      <main>
        <h1>{active === dashboard ? "CreatorOS" : active.name}</h1>
        <p className="description">{active.description}</p>

        {active === dashboard ? (
          <>
            <h2>Planned features</h2>
            <ul>
              {plannedSections.map((section) => (
                <li key={section.name}>
                  <strong>{section.name}</strong>
                  <span>{section.description}</span>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p className="notice">This section has not been built yet.</p>
        )}
      </main>
    </div>
  );
}
