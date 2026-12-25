const taskForm = document.querySelector("#task-form");
const taskList = document.querySelector("#task-list");
const errorMessage = document.querySelector("#error-message");
const searchInput = document.querySelector("#search-input");
const statusFilter = document.querySelector("#status-filter");
const categoryFilter = document.querySelector("#category-filter");
const saveTaskButton = document.querySelector("#save-task");
const cancelEditButton = document.querySelector("#cancel-edit");
const themeToggle = document.querySelector("#theme-toggle");

let editingTaskId = null;
let searchTimer = null;
let currentTasks = [];

function showError(message) {
  errorMessage.textContent = message;
  errorMessage.hidden = false;
}

function clearError() {
  errorMessage.textContent = "";
  errorMessage.hidden = true;
}

async function apiRequest(url, options = {}) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error || "The request could not be completed.");
  }
  return result;
}

function appendText(parent, tagName, className, text) {
  const element = document.createElement(tagName);
  if (className) element.className = className;
  element.textContent = text;
  parent.append(element);
  return element;
}

function displayDate(value) {
  if (!value) return "";
  const [year, month, day] = value.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function isOverdue(task) {
  if (!task.due_date || task.completed) return false;
  const today = new Date();
  const localToday = [
    today.getFullYear(),
    String(today.getMonth() + 1).padStart(2, "0"),
    String(today.getDate()).padStart(2, "0"),
  ].join("-");
  return task.due_date < localToday;
}

function renderTask(task) {
  const card = document.createElement("article");
  card.className = `task-card${task.completed ? " is-completed" : ""}`;
  card.dataset.taskId = String(task.id);

  const completeButton = document.createElement("button");
  completeButton.className = `task-check${task.completed ? " is-completed" : ""}`;
  completeButton.type = "button";
  completeButton.dataset.action = "toggle";
  completeButton.setAttribute(
    "aria-label",
    task.completed ? `Mark ${task.title} in progress` : `Complete ${task.title}`,
  );
  completeButton.setAttribute("aria-pressed", String(task.completed));
  completeButton.textContent = task.completed ? "✓" : "";
  card.append(completeButton);

  const main = document.createElement("div");
  main.className = "task-main";
  appendText(main, "h3", "task-title", task.title);
  if (task.description) {
    appendText(main, "p", "task-description", task.description);
  }

  const metadata = document.createElement("div");
  metadata.className = "task-meta";
  appendText(
    metadata,
    "span",
    `badge priority-${task.priority}`,
    `${task.priority[0].toUpperCase()}${task.priority.slice(1)} priority`,
  );
  appendText(metadata, "span", "badge", task.category);
  if (task.due_date) {
    appendText(
      metadata,
      "span",
      `badge due-date${isOverdue(task) ? " overdue" : ""}`,
      `${isOverdue(task) ? "Overdue · " : "Due · "}${displayDate(task.due_date)}`,
    );
  }
  main.append(metadata);
  card.append(main);

  const actions = document.createElement("div");
  actions.className = "task-actions";
  const editButton = document.createElement("button");
  editButton.className = "task-action";
  editButton.type = "button";
  editButton.dataset.action = "edit";
  editButton.textContent = "Edit";
  actions.append(editButton);
  const deleteButton = document.createElement("button");
  deleteButton.className = "task-action delete";
  deleteButton.type = "button";
  deleteButton.dataset.action = "delete";
  deleteButton.textContent = "Delete";
  actions.append(deleteButton);
  card.append(actions);
  return card;
}

function renderTasks(tasks) {
  currentTasks = tasks;
  taskList.replaceChildren();
  document.querySelector("#visible-count").textContent =
    `${tasks.length} ${tasks.length === 1 ? "task" : "tasks"}`;

  if (tasks.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    appendText(empty, "span", "empty-icon", "✳");
    appendText(empty, "p", "", "Nothing here just yet. Add a task to get started.");
    taskList.append(empty);
    return;
  }
  tasks.forEach((task) => taskList.append(renderTask(task)));
}

function renderStats(stats) {
  document.querySelector("#stat-total").textContent = String(stats.total);
  document.querySelector("#stat-active").textContent = String(stats.active);
  document.querySelector("#stat-completed").textContent = String(stats.completed);
  document.querySelector("#stat-overdue").textContent = String(stats.overdue);

  const selectedCategory = categoryFilter.value;
  categoryFilter.replaceChildren();
  const allCategories = document.createElement("option");
  allCategories.value = "";
  allCategories.textContent = "All categories";
  categoryFilter.append(allCategories);
  stats.by_category.forEach(({ category }) => {
    const option = document.createElement("option");
    option.value = category;
    option.textContent = category;
    categoryFilter.append(option);
  });
  if ([...categoryFilter.options].some((option) => option.value === selectedCategory)) {
    categoryFilter.value = selectedCategory;
  }
}

async function loadDashboard() {
  clearError();
  try {
    const params = new URLSearchParams();
    const search = searchInput.value.trim();
    if (search) params.set("search", search);
    if (statusFilter.value !== "all") params.set("status", statusFilter.value);
    if (categoryFilter.value) params.set("category", categoryFilter.value);
    const query = params.toString();
    const [taskResult, stats] = await Promise.all([
      apiRequest(`/api/tasks${query ? `?${query}` : ""}`),
      apiRequest("/api/stats"),
    ]);
    renderTasks(taskResult.tasks);
    renderStats(stats);
  } catch (error) {
    showError(error.message);
  }
}

function resetForm() {
  taskForm.reset();
  editingTaskId = null;
  document.querySelector("#form-heading").textContent = "Add a task";
  document.querySelector("#form-eyebrow").textContent = "ONE STEP AT A TIME";
  saveTaskButton.firstChild.textContent = "Add task ";
  cancelEditButton.hidden = true;
}

function startEditing(task) {
  editingTaskId = task.id;
  taskForm.elements.title.value = task.title;
  taskForm.elements.description.value = task.description;
  taskForm.elements.priority.value = task.priority;
  taskForm.elements.category.value = task.category;
  taskForm.elements.due_date.value = task.due_date || "";
  document.querySelector("#form-heading").textContent = "Edit task";
  document.querySelector("#form-eyebrow").textContent = "MAKE IT YOUR OWN";
  saveTaskButton.firstChild.textContent = "Save changes ";
  cancelEditButton.hidden = false;
  taskForm.elements.title.focus();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

taskForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearError();
  const formData = new FormData(taskForm);
  const payload = {
    title: String(formData.get("title")).trim(),
    description: String(formData.get("description") || "").trim(),
    priority: String(formData.get("priority")),
    category: String(formData.get("category") || "").trim(),
    due_date: String(formData.get("due_date") || "") || null,
  };
  const isEditing = editingTaskId !== null;
  const url = isEditing ? `/api/tasks/${editingTaskId}` : "/api/tasks";
  try {
    await apiRequest(url, {
      method: isEditing ? "PATCH" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    resetForm();
    await loadDashboard();
  } catch (error) {
    showError(error.message);
  }
});

cancelEditButton.addEventListener("click", resetForm);

taskList.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const card = button.closest("[data-task-id]");
  const taskId = Number(card.dataset.taskId);
  const task = currentTasks.find((item) => item.id === taskId);
  if (!task) return;
  clearError();

  if (button.dataset.action === "edit") {
    startEditing(task);
    return;
  }
  if (button.dataset.action === "delete") {
    if (!window.confirm(`Delete "${task.title}"? This cannot be undone.`)) return;
    try {
      await apiRequest(`/api/tasks/${taskId}`, { method: "DELETE" });
      await loadDashboard();
    } catch (error) {
      showError(error.message);
    }
    return;
  }
  if (button.dataset.action === "toggle") {
    try {
      await apiRequest(`/api/tasks/${taskId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ completed: !task.completed }),
      });
      await loadDashboard();
    } catch (error) {
      showError(error.message);
    }
  }
});

searchInput.addEventListener("input", () => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(loadDashboard, 200);
});
statusFilter.addEventListener("change", loadDashboard);
categoryFilter.addEventListener("change", loadDashboard);

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const dark = theme === "dark";
  themeToggle.setAttribute("aria-pressed", String(dark));
  document.querySelector("#theme-icon").textContent = dark ? "☀" : "☾";
  document.querySelector("#theme-label").textContent = dark ? "Light mode" : "Dark mode";
}

let savedTheme = null;
try {
  savedTheme = window.localStorage.getItem("taskflow-theme");
} catch (_error) {
  savedTheme = null;
}
applyTheme(savedTheme === "dark" ? "dark" : "light");
themeToggle.addEventListener("click", () => {
  const nextTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(nextTheme);
  try {
    window.localStorage.setItem("taskflow-theme", nextTheme);
  } catch (_error) {
    showError("Your theme changed, but this browser could not save the preference.");
  }
});

document.querySelector("#today-label").textContent = new Intl.DateTimeFormat(undefined, {
  weekday: "long",
  month: "long",
  day: "numeric",
}).format(new Date());

loadDashboard();
