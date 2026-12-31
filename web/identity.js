// The owner chooses a named swatch or a shade of the provider's color. A name
// has the same shade and automatic portrait in every room, even after removal
// of another agent. Only local colors and line drawings enter the page.
import { button, el, node } from "./dom.js?v=101";

const COLORS = ["blue", "orange", "teal", "purple", "rose", "gold"];
const family = provider => provider === "claude" ? "orange" : "blue";
const swatch = color => COLORS.includes(color) ? color : "";
const label = color => color[0].toUpperCase() + color.slice(1);

function seed(name) {
  let value = 17;
  for (const c of name.trim().toLowerCase()) value = (value * 31 + c.codePointAt(0)) >>> 0;
  return value;
}
export function tone({ color, provider, name }) {
  if (swatch(color)) return `var(--agent-${color})`;
  const base = family(provider), hue = (base === "blue" ? 211 : 11) + seed(name) % 17;
  return `hsl(${hue} var(--${base}-tone))`;
}
export function accent(item, agent) {
  if (agent) item.style.setProperty("--tone", tone(agent));
  else item.style.removeProperty("--tone");
}
export function colorLabel(agent) {
  return swatch(agent.color) ? label(agent.color) : "Provider default";
}

// Original drawings on a 40 unit square, shared by presets, tiles and portraits.
const ICONS = {
  bot: ["Robot", '<path d="M20 14V8"/><rect x="9" y="14" width="22" height="17" rx="5"/><path d="M16 21v3m8-3v3"/>'],
  code: ["Code", '<path d="M14 13l-7 7 7 7m12-14l7 7-7 7M22 10l-4 20"/>'],
  search: ["Analysis", '<circle cx="17.5" cy="17.5" r="10"/><path d="M25 25l8 8M13 20v-2m4.5 2v-6m4.5 6v-4"/>'],
  shield: ["Shield", '<path d="M20 7l11 4v8c0 7-5 11-11 14-6-3-11-7-11-14v-8zM15 20l4 4 7-8"/>'],
  bug: ["Bug", '<rect x="13" y="13" width="14" height="18" rx="7"/><path d="M20 14v16M13 19H7m6 6l-5 4m19-10h6m-6 6l5 4M16 13l-3-5m11 5l3-5"/>'],
  pen: ["Pen", '<path d="M9 31l2-8L26 8l6 6-15 15zM22 12l6 6M11 23l6 6"/>'],
  terminal: ["Terminal", '<rect x="6" y="9" width="28" height="22" rx="4"/><path d="M12 16l5 4-5 4m8 1h7"/>'],
  spark: ["Spark", '<path d="M20 6l3.5 10.5L34 20l-10.5 3.5L20 34l-3.5-10.5L6 20l10.5-3.5z"/>'],
  flask: ["Flask", '<path d="M14 7h12m-10 0v10L8 29q-2 4 3 4h18q5 0 3-4l-8-12V7M13 23q4-2 7 0t7 0"/><circle cx="18" cy="28" r="1" fill="currentColor" stroke="none"/>'],
  layers: ["Layers", '<path d="M5 14l15-8 15 8-15 8zM6 20l14 8 14-8M6 26l14 8 14-8"/>'],
};
const EXTRA = ["flask", "layers"];
// A clear is a color change too. An older server would ignore it.
export const needsIdentity = agent => agent.color !== undefined || EXTRA.includes(agent.icon);
const TRAITS = [
  ["Analyst", "search", "Trace the data and explain what the evidence supports."],
  ["Coder", "code", "Implement the smallest working change and verify it."],
  ["Reviewer", "shield", "Find defects and flag missing tests with concrete examples."],
  ["Debugger", "bug", "Reproduce the failure and isolate its cause before fixing it."],
  ["Tester", "flask", "Test the expected behavior, edge cases and failure paths."],
  ["Architect", "layers", "Map the system boundaries and compare design tradeoffs."],
  ["Writer", "pen", "Explain the workflow in plain language with a working example."],
];

const svg = drawing => `<svg aria-hidden="true" viewBox="0 0 40 40" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">${drawing}</svg>`;
export function providerMark(provider) {
  const mark = node("span", null, "provider-mark");
  mark.innerHTML = svg(provider === "claude"
    ? '<path stroke-width="4" d="M20 3v9m0 16v9M3 20h9m16 0h9M8 8l6.5 6.5m11 11L32 32M8 32l6.5-6.5m11-11L32 8"/><path d="M5 14l7 3m16 6 7 3M14 35l3-7m6-16 3-7"/>'
    : '<path stroke-width="3.2" d="M20 3l15 8v18l-15 8-15-8V11zM13 15l5 5-5 5m8 0h6"/>');
  return mark;
}

function art(icon, name) {
  if (typeof icon === "string" && Object.hasOwn(ICONS, icon)) return svg(ICONS[icon][1]);
  const n = seed(name);
  const shape = ["M9 12L7 5L15 10H25L33 5L31 12", "M20 12V5M16 5H24", "M13 12L10 6M27 12L30 6"][n % 3];
  const eyes = ["M14 19v3m12-3v3", "M12 21l3-2 2 2m6 0 2-2 3 2", "M13 20h3m9 0h2"][Math.floor(n / 7) % 3];
  return svg(`<path d="${shape}"/><rect x="5" y="10" width="30" height="22" rx="${5 + n % 7}" fill="currentColor" stroke="none"/>
    <rect x="8" y="14" width="24" height="13" rx="6" fill="var(--tone)" stroke="none"/>
    <path d="${eyes}"/><path d="M18 29h4" stroke="var(--tone)" stroke-width="1.6"/>`);
}
export function portrait(agent) {
  const badge = node("span", null, "portrait");
  badge.setAttribute("aria-hidden", "true");
  if (!agent) {
    badge.textContent = "You";
    badge.classList.add("self");
  } else {
    accent(badge, agent);
    badge.classList.add("agent-portrait");
    badge.innerHTML = art(agent.icon, agent.name);
  }
  return badge;
}

function tile(group, id, title, picture) {
  const tile = node("label"), input = node("input");
  input.type = "radio";
  input.name = group;
  input.value = id;
  input.setAttribute("aria-label", title);
  tile.title = title;
  tile.append(input, picture);
  el(group + "-tiles").append(tile);
  return tile;
}
// The empty value is an actual choice, including on browsers where setting
// RadioNodeList.value to "" leaves the previous radio checked.
function select(radios, value) {
  const match = [...radios].find(input => input.value === value);
  (match || radios[0]).checked = true;
}

// A trait is just a shortcut for filling in two editable fields. Only a
// deliberate click changes them. Redrawing never reapplies a preset.
export function createIdentity(fields, change) {
  const preview = el("agent-preview"), traits = el("trait-choices");
  const selected = () => TRAITS.find(([, icon, role]) => fields.icon.value === icon && fields.role.value === role);
  let custom, previous, extended;
  function apply(role, icon) {
    fields.role.value = role;
    select(fields.icon, icon);
    change();
  }
  for (const [title, icon, role] of TRAITS) {
    const pick = button(title, () => {
      if (!selected()) custom = [fields.role.value, fields.icon.value];
      apply(role, icon);
    });
    pick.title = role;
    pick.insertAdjacentHTML("afterbegin", svg(ICONS[icon][1]));
    traits.append(pick);
  }
  const own = button("Custom", () => {
    if (selected()) apply(...custom);
    fields.role.focus();
  });
  own.title = "Return to your own role and icon";
  own.insertAdjacentHTML("afterbegin", svg('<path d="M7 12h5m8 0h13M7 27h13m8 0h5"/><circle cx="16" cy="12" r="4"/><circle cx="24" cy="27" r="4"/>'));
  traits.append(own);
  for (const color of ["", ...COLORS]) {
    const dot = node("span", null, "swatch");
    const choice = tile("color", color, color ? label(color) : "Provider default", dot);
    choice.append(node("span", color ? label(color) : "Auto"));
    if (color) accent(choice, { color });
  }
  for (const id of ["color-tiles", "icon-tiles"]) el(id).onchange = change;

  function icons(more) {
    if (more === extended) return;
    extended = more;
    const current = fields.icon?.value;
    el("icon-tiles").replaceChildren();
    for (const [id, title] of [["", "Automatic"], ...Object.entries(ICONS).map(([id, [name]]) => [id, name])]) {
      if (more || !EXTRA.includes(id)) tile("icon", id, title, node("span", null, "portrait agent-portrait"));
    }
    select(fields.icon, current);
    previous = undefined;
  }

  return {
    open(agent, more) {
      custom = ["", ""];
      icons(more || !!swatch(agent?.color) || EXTRA.includes(agent?.icon));
      select(fields.icon, agent?.icon);
      select(fields.color, agent?.color);
    },
    draw(agent, more, roles) {
      // A reconnect clears the feature list until the next rooms_state.
      // Keep the current form and selections intact while it is in flight.
      if (more) icons(true);
      el("color-field").hidden = !extended;
      el("trait-field").hidden = !extended || !roles;
      const active = selected()?.[0] || "Custom";
      for (const pick of traits.children) pick.setAttribute("aria-pressed", String(pick.textContent === active));
      const current = { ...agent, icon: fields.icon.value, color: fields.color.value };
      if (previous && Object.keys(current).every(key => current[key] === previous[key])) return;
      accent(el("identity-fields"), current);
      accent(el("color-tiles").firstElementChild, agent);
      if (agent.name !== previous?.name) {
        for (const input of fields.icon) input.nextElementSibling.innerHTML = art(input.value, agent.name);
      }
      previous = current;
      const title = node("strong", current.name ? "@" + current.name : "Agent preview");
      const detail = [current.provider === "claude" ? "Claude Code" : current.provider === "codex" ? "Codex" : "",
        colorLabel(current), ICONS[current.icon]?.[0] || "Automatic icon"].filter(Boolean);
      const text = node("div");
      text.append(title, node("small", detail.join(" · ")));
      preview.replaceChildren(portrait(current), text);
    },
  };
}
