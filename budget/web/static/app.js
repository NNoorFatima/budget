/* Progressive enhancement only. Every screen works with JavaScript disabled -
   these are plain HTML forms - so this file adds polish, never behaviour.

   The split screen is the one place that benefits most: adding rows and
   showing the running shortfall as you type saves submitting a split that the
   server will only reject. The server still validates everything. */

function setupSplitForm() {
  const form = document.getElementById("split-form");
  if (!form) return;

  const totalEl = document.querySelector("[data-total]");
  const totalMinor = totalEl ? parseInt(totalEl.dataset.total, 10) : 0;

  const money = (minor) =>
    "Rs. " + (minor / 100).toLocaleString("en-PK", { minimumFractionDigits: 2 });

  // Row removal is delegated, so it works on rows added later too.
  form.addEventListener("click", (event) => {
    const button = event.target.closest(".remove-row");
    if (!button) return;
    const row = button.closest(".split-row, .item-row");
    const container = row.parentElement;
    if (container.children.length > 1) row.remove();
    else row.querySelectorAll("input").forEach((i) => (i.value = ""));
    refresh();
  });

  const cloneInto = (containerId) => {
    const container = document.getElementById(containerId);
    if (!container || !container.lastElementChild) return;
    const row = container.lastElementChild.cloneNode(true);
    row.querySelectorAll("input").forEach((input) => (input.value = ""));
    container.appendChild(row);
    const first = row.querySelector("input");
    if (first) first.focus();
    refresh();
  };

  const addPerson = document.getElementById("add-person");
  if (addPerson) addPerson.addEventListener("click", () => cloneInto("person-rows"));

  const addItem = document.getElementById("add-item");
  if (addItem) addItem.addEventListener("click", () => cloneInto("item-rows"));

  // Quick buttons under each item's "shared by" field, built from the
  // participant list. Tapping a name toggles it in and out of that item.
  const participantsField = document.getElementById("participants");

  function participantNames() {
    if (!participantsField) return [];
    return participantsField.value
      .split(/[,;]/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function renderQuickPicks() {
    const names = participantNames();
    document.querySelectorAll(".item-row").forEach((row) => {
      const whoInput = row.querySelector(".who-input");
      if (!whoInput) return;
      let picks = row.querySelector(".who-picks");
      if (!picks) {
        picks = document.createElement("div");
        picks.className = "who-picks";
        whoInput.insertAdjacentElement("afterend", picks);
      }
      const chosen = whoInput.value
        .split(/[,;]/)
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean);
      picks.innerHTML = "";
      names.forEach((name) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "who-pick" + (chosen.includes(name.toLowerCase()) ? " on" : "");
        chip.textContent = name;
        chip.addEventListener("click", () => {
          const current = whoInput.value.split(/[,;]/).map((s) => s.trim()).filter(Boolean);
          const at = current.findIndex((n) => n.toLowerCase() === name.toLowerCase());
          if (at >= 0) current.splice(at, 1);
          else current.push(name);
          whoInput.value = current.join(", ");
          renderQuickPicks();
        });
        picks.appendChild(chip);
      });
    });
  }

  // Running total, so the shortfall is visible before submitting.
  const tally = document.getElementById("tally");
  const tallySum = document.getElementById("tally-sum");
  const tallyDiff = document.getElementById("tally-diff");

  function refresh() {
    renderQuickPicks();
    if (!tally || !totalMinor) return;
    let sum = 0;
    document.querySelectorAll(".amount-input").forEach((input) => {
      const value = parseFloat((input.value || "").replace(/,/g, ""));
      if (!isNaN(value)) sum += Math.round(value * 100);
    });
    tally.hidden = false;
    tallySum.textContent = money(sum);
    const difference = totalMinor - sum;
    tally.classList.toggle("balanced", difference === 0);
    if (difference === 0) tallyDiff.textContent = "Balanced";
    else if (difference > 0) tallyDiff.textContent = money(difference) + " left";
    else tallyDiff.textContent = money(-difference) + " over";
  }

  form.addEventListener("input", refresh);
  refresh();
}

// Register the service worker so the app is installable to the home screen.
// Requires a secure context: https, or localhost. Over a plain LAN IP the
// browser refuses, and the app still works as a normal page.
if ("serviceWorker" in navigator && window.isSecureContext) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {
      /* Installability is a bonus; never surface this to the user. */
    });
  });
}

document.addEventListener("DOMContentLoaded", () => {
  // Typing a new category name should clear any selected chip, so the form
  // cannot submit two conflicting category choices.
  const newCategory = document.getElementById("new_category_name");
  if (newCategory) {
    newCategory.addEventListener("input", () => {
      if (!newCategory.value.trim()) return;
      document
        .querySelectorAll('input[name="category_id"]:checked')
        .forEach((radio) => (radio.checked = false));
    });
  }

  setupSplitForm();

  // Guard against double submission on a slow connection, which would
  // otherwise classify the transaction twice.
  document.querySelectorAll("form").forEach((form) => {
    form.addEventListener("submit", () => {
      form.querySelectorAll("button[type=submit]").forEach((button) => {
        button.disabled = true;
        button.style.opacity = "0.6";
      });
    });
  });
});
