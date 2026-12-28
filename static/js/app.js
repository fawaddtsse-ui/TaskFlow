const csrfMeta = document.querySelector('meta[name="csrf-token"]');
const authScreen = document.querySelector("#auth-screen");
const dashboard = document.querySelector("#dashboard");
const authError = document.querySelector("#auth-error");
const errorMessage = document.querySelector("#error-message");
const accountActions = document.querySelector("#account-actions");
const taskForm = document.querySelector("#task-form");
const taskList = document.querySelector("#task-list");
const searchInput = document.querySelector("#search-input");
const statusFilter = document.querySelector("#status-filter");
const categoryFilter = document.querySelector("#category-filter");
const priorityFilter = document.querySelector("#priority-filter");
const titleFilter = document.querySelector("#title-filter");
const descriptionFilter = document.querySelector("#description-filter");
const tagFilter = document.querySelector("#tag-filter");
const dueFromFilter = document.querySelector("#due-from-filter");
const dueToFilter = document.querySelector("#due-to-filter");
const sharedUserFilter = document.querySelector("#shared-user-filter");
const attachmentInput = document.querySelector("#attachment-input");
const shareDialog = document.querySelector("#share-dialog");
const importInput = document.querySelector("#import-input");
const templateSelect = document.querySelector("#template-select");
const historyPanel = document.querySelector("#history-dialog");

let editingTaskId = null;
let selectedShareTask = null;
let attachmentTaskId = null;
let filterTimer = null;
let currentTasks = [];
let currentPage = 1;
let dashboardRequestId = 0;
const selectedTaskIds = new Set();

function setCsrfToken(token) {
  if (token) csrfMeta.content = token;
}

function showAuthError(message) {
  authError.textContent = message;
  authError.hidden = false;
}

function clearAuthError() {
  authError.textContent = "";
  authError.hidden = true;
}

function showError(message) {
  errorMessage.textContent = message;
  errorMessage.hidden = false;
}

function showShareError(message) {
  const shareError = document.querySelector("#share-error");
  shareError.textContent = message;
  shareError.hidden = false;
}

function clearShareError() {
  const shareError = document.querySelector("#share-error");
  shareError.textContent = "";
  shareError.hidden = true;
}

function clearError() {
  errorMessage.textContent = "";
  errorMessage.hidden = true;
}

async function apiRequest(url, options = {}) {
  const headers = new Headers(options.headers || {});
  const method = (options.method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers.set("X-CSRFToken", csrfMeta.content);
  }
  const response = await fetch(url, { ...options, headers, credentials: "same-origin" });
  let result;
  try {
    result = await response.json();
  } catch (_error) {
    throw new Error("The server returned an invalid response.");
  }
  if (response.status === 401 && !url.startsWith("/api/auth/")) {
    showSignedOut();
    showAuthError(result.error || "Your session expired. Please sign in again.");
  }
  if (!response.ok) {
    throw new Error(result.error || "The request could not be completed.");
  }
  return result;
}

async function postJson(url, payload) {
  return apiRequest(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

function updateBulkBar() {
  const bar = document.querySelector("#bulk-bar");
  if (!bar) return;
  bar.hidden = selectedTaskIds.size === 0;
  document.querySelector("#bulk-count").textContent =
    `${selectedTaskIds.size} selected`;
}

function clearTaskSelection() {
  selectedTaskIds.clear();
  document
    .querySelectorAll(".task-select")
    .forEach((box) => { box.checked = false; });
  updateBulkBar();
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

function createAction(label, action, className = "task-action") {
  const button = document.createElement("button");
  button.className = className;
  button.type = "button";
  button.dataset.action = action;
  button.textContent = label;
  return button;
}

function renderAttachmentList(task, container) {
  apiRequest(`/api/tasks/${task.id}/attachments`)
    .then(({ attachments }) => {
      container.replaceChildren();
      if (attachments.length === 0) {
        appendText(container, "p", "attachment-empty", "No files attached yet.");
      }
      attachments.forEach((attachment) => {
        const row = document.createElement("div");
        row.className = "attachment-row";
        const link = document.createElement("a");
        link.href = `/api/attachments/${attachment.id}/download`;
        link.textContent = `${attachment.filename} · ${formatBytes(attachment.size)}`;
        row.append(link);
        if (task.can_edit) {
          const remove = createAction("Remove", "delete-attachment", "task-action delete");
          remove.dataset.attachmentId = String(attachment.id);
          row.append(remove);
        }
        container.append(row);
      });
      container.hidden = false;
    })
    .catch((error) => showError(error.message));
}

function formatBytes(size) {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function renderTask(task) {
  const card = document.createElement("article");
  card.className = `task-card${task.completed ? " is-completed" : ""}`;
  card.dataset.taskId = String(task.id);

  const completeButton = document.createElement("button");
  completeButton.className = `task-check${task.completed ? " is-completed" : ""}`;
  completeButton.type = "button";
  completeButton.dataset.action = "toggle";
  completeButton.disabled = !task.can_edit;
  completeButton.setAttribute(
    "aria-label",
    task.completed ? `Mark ${task.title} in progress` : `Complete ${task.title}`,
  );
  completeButton.setAttribute("aria-pressed", String(task.completed));
  completeButton.textContent = task.completed ? "✓" : "";
  card.append(completeButton);

  const main = document.createElement("div");
  main.className = "task-main";
  const titleRow = document.createElement("div");
  titleRow.className = "task-title-row";
  if (task.can_edit) {
    const select = document.createElement("input");
    select.type = "checkbox";
    select.className = "task-select";
    select.checked = selectedTaskIds.has(task.id);
    select.setAttribute("aria-label", `Select ${task.title} for bulk actions`);
    titleRow.append(select);
  }
  appendText(titleRow, "h3", "task-title", task.title);
  if (task.permission !== "owner") {
    appendText(titleRow, "span", "badge shared-badge", `${task.permission} · ${task.owner}`);
  }
  main.append(titleRow);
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
  if (task.recurrence) {
    appendText(metadata, "span", "badge recurrence-badge", `Repeats ${task.recurrence}`);
  }
  if (task.is_blocked) {
    appendText(metadata, "span", "badge blocked-badge", "Blocked");
  }
  task.tags.forEach((tag) => appendText(metadata, "span", "badge tag-badge", `#${tag}`));
  if (task.subtask_count) {
    appendText(
      metadata,
      "span",
      "badge",
      `Checklist ${task.completed_subtask_count}/${task.subtask_count}`,
    );
  }
  if (task.due_date) {
    appendText(
      metadata,
      "span",
      `badge due-date${isOverdue(task) ? " overdue" : ""}`,
      `${isOverdue(task) ? "Overdue · " : "Due · "}${displayDate(task.due_date)}`,
    );
  }
  main.append(metadata);

  const attachmentPanel = document.createElement("div");
  attachmentPanel.className = "attachment-list";
  attachmentPanel.hidden = true;
  main.append(attachmentPanel);
  const checklistPanel = document.createElement("div");
  checklistPanel.className = "checklist-panel";
  checklistPanel.hidden = true;
  main.append(checklistPanel);
  card.append(main);

  const actions = document.createElement("div");
  actions.className = "task-actions";
  if (task.can_edit) actions.append(createAction("Edit", "edit"));
  actions.append(createAction(`Files (${task.attachment_count})`, "attachments"));
  actions.append(createAction("Checklist", "checklist"));
  actions.append(createAction("History", "history"));
  if (task.can_edit) actions.append(createAction("Add file", "add-attachment"));
  if (task.can_share) actions.append(createAction("Share", "share"));
  if (task.can_delete) actions.append(createAction("Delete", "delete", "task-action delete"));
  card.append(actions);
  return card;
}

function renderTasks(tasks, pagination) {
  currentTasks = tasks;
  selectedTaskIds.clear();
  updateBulkBar();
  taskList.replaceChildren();
  document.querySelector("#visible-count").textContent =
    `${tasks.length} shown · ${pagination.total} total`;
  document.querySelector("#page-label").textContent =
    `Page ${pagination.page} of ${Math.max(pagination.pages, 1)}`;
  document.querySelector("#previous-page").disabled = !pagination.has_previous;
  document.querySelector("#next-page").disabled = !pagination.has_next;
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

async function renderChecklist(task, panel) {
  try {
    const result = await apiRequest(`/api/tasks/${task.id}/subtasks`);
    panel.replaceChildren();
    if (task.can_edit) panel.append(createAction("Add checklist item", "add-subtask"));
    const list = document.createElement("ul");
    list.className = "subtask-list";
    result.subtasks.forEach((subtask) => {
      const item = document.createElement("li");
      const toggle = createAction(
        `${subtask.completed ? "✓" : "○"} ${subtask.title}`,
        "toggle-subtask",
        "subtask-toggle",
      );
      toggle.dataset.subtaskId = String(subtask.id);
      toggle.dataset.completed = String(subtask.completed);
      toggle.disabled = !task.can_edit;
      item.append(toggle);
      if (task.can_edit) {
        const remove = createAction("Remove", "delete-subtask", "task-action delete");
        remove.dataset.subtaskId = String(subtask.id);
        item.append(remove);
      }
      list.append(item);
    });
    if (result.subtasks.length === 0) {
      appendText(list, "li", "attachment-empty", "No checklist items yet.");
    }
    panel.append(list);
    panel.hidden = false;
  } catch (error) {
    showError(error.message);
  }
}

async function showTaskHistory(task) {
  try {
    const result = await apiRequest(`/api/tasks/${task.id}/activity`);
    document.querySelector("#history-heading").textContent = `Activity · ${task.title}`;
    const list = document.querySelector("#history-list");
    list.replaceChildren();
    if (result.activity.length === 0) {
      appendText(list, "p", "attachment-empty", "No activity recorded yet.");
    }
    result.activity.forEach((item) => {
      const row = document.createElement("article");
      row.className = "history-item";
      appendText(row, "strong", "", item.action.replaceAll("_", " "));
      appendText(row, "p", "", `${item.actor} · ${item.details}`);
      appendText(row, "time", "", new Date(item.created_at).toLocaleString());
      list.append(row);
    });
    historyPanel.hidden = false;
    historyPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    showError(error.message);
  }
}

function renderStats(stats) {
  document.querySelector("#stat-total").textContent = String(stats.total);
  document.querySelector("#stat-active").textContent = String(stats.active);
  document.querySelector("#stat-completed").textContent = String(stats.completed);
  document.querySelector("#stat-overdue").textContent = String(stats.overdue);
  document.querySelector("#stat-completion-rate").textContent = String(stats.completion_rate);

  const selectedCategory = categoryFilter.value;
  categoryFilter.replaceChildren();
  const allCategories = document.createElement("option");
  allCategories.value = "";
  allCategories.textContent = "All categories";
  categoryFilter.append(allCategories);
  stats.categories.forEach((category) => {
    const option = document.createElement("option");
    option.value = category;
    option.textContent = category;
    categoryFilter.append(option);
  });
  if ([...categoryFilter.options].some((option) => option.value === selectedCategory)) {
    categoryFilter.value = selectedCategory;
  }

  const breakdown = document.querySelector("#priority-breakdown");
  breakdown.replaceChildren();
  for (const priority of ["high", "medium", "low"]) {
    const count = stats.by_priority[priority] || 0;
    const row = document.createElement("div");
    row.className = "priority-row";
    appendText(row, "span", `priority-dot priority-dot-${priority}`, "");
    appendText(row, "span", "priority-name", `${priority[0].toUpperCase()}${priority.slice(1)}`);
    const track = document.createElement("div");
    track.className = "priority-track";
    const bar = document.createElement("progress");
    bar.className = `priority-bar priority-bar-${priority}`;
    bar.max = Math.max(stats.total, 1);
    bar.value = count;
    bar.setAttribute("aria-label", `${count} ${priority} priority tasks`);
    track.append(bar);
    row.append(track);
    appendText(row, "span", "priority-count", String(count));
    breakdown.append(row);
  }

  const workload = document.querySelector("#workload-summary");
  if (workload) {
    const streak = stats.completion_streak_days || 0;
    workload.textContent =
      `Due today: ${stats.due_today || 0} · Next 7 days: ${stats.due_next_7_days || 0} · ` +
      `Completed in last 7 days: ${stats.completed_last_7_days || 0} · ` +
      `Completion streak: ${streak} day${streak === 1 ? "" : "s"}`;
  }
}

async function loadDashboard(page = currentPage) {
  const requestId = ++dashboardRequestId;
  currentPage = page;
  clearError();
  const params = new URLSearchParams();
  params.set("page", String(page));
  params.set("per_page", "50");
  const filters = [
    ["search", searchInput.value.trim()],
    ["title", titleFilter.value.trim()],
    ["description", descriptionFilter.value.trim()],
    ["tag", tagFilter.value.trim()],
    ["status", statusFilter.value === "all" ? "" : statusFilter.value],
    ["category", categoryFilter.value],
    ["priority", priorityFilter.value],
    ["due_from", dueFromFilter.value],
    ["due_to", dueToFilter.value],
    ["shared_user", sharedUserFilter.value.trim()],
  ];
  filters.forEach(([key, value]) => {
    if (value) params.set(key, value);
  });
  try {
    const query = params.toString();
    const [taskResult, stats] = await Promise.all([
      apiRequest(`/api/tasks${query ? `?${query}` : ""}`),
      apiRequest("/api/stats"),
    ]);
    if (requestId !== dashboardRequestId) return;
    renderTasks(taskResult.tasks, taskResult.pagination);
    renderStats(stats);
  } catch (error) {
    if (requestId === dashboardRequestId) showError(error.message);
  }
}

function resetForm() {
  taskForm.reset();
  editingTaskId = null;
  document.querySelector("#form-heading").textContent = "Add a task";
  document.querySelector("#form-eyebrow").textContent = "ONE STEP AT A TIME";
  document.querySelector("#save-task").firstChild.textContent = "Add task ";
  document.querySelector("#cancel-edit").hidden = true;
}

function startEditing(task) {
  editingTaskId = task.id;
  taskForm.elements.title.value = task.title;
  taskForm.elements.description.value = task.description;
  taskForm.elements.priority.value = task.priority;
  taskForm.elements.category.value = task.category;
  taskForm.elements.due_date.value = task.due_date || "";
  taskForm.elements.recurrence.value = task.recurrence || "";
  taskForm.elements.tags.value = task.tags.join(", ");
  document.querySelector("#form-heading").textContent = "Edit task";
  document.querySelector("#form-eyebrow").textContent = "MAKE IT YOUR OWN";
  document.querySelector("#save-task").firstChild.textContent = "Save changes ";
  document.querySelector("#cancel-edit").hidden = false;
  taskForm.elements.title.focus();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function updateAuthToken(response) {
  setCsrfToken(response.csrf_token);
}

function showSignedOut() {
  authScreen.hidden = false;
  dashboard.hidden = true;
  accountActions.hidden = true;
  notificationsPanel.hidden = true;
  historyPanel.hidden = true;
  document.querySelector("#notifications-toggle").setAttribute("aria-expanded", "false");
}

function showSignedIn(user) {
  authScreen.hidden = true;
  dashboard.hidden = false;
  accountActions.hidden = false;
  document.querySelector("#account-name").textContent = user.username;
  clearAuthError();
  loadDashboard();
  loadNotifications();
  loadTemplates();
}

async function loadAuthState() {
  try {
    const result = await apiRequest("/api/auth/me");
    if (result.authenticated) showSignedIn(result.user);
    else showSignedOut();
  } catch (error) {
    showAuthError(error.message);
    showSignedOut();
  }
}

function switchAuthTab(tab) {
  const loginSelected = tab === "login";
  document.querySelector("#login-form").hidden = !loginSelected;
  document.querySelector("#register-form").hidden = loginSelected;
  document.querySelector("#login-tab").classList.toggle("is-active", loginSelected);
  document.querySelector("#register-tab").classList.toggle("is-active", !loginSelected);
  document.querySelector("#login-tab").setAttribute("aria-selected", String(loginSelected));
  document.querySelector("#register-tab").setAttribute("aria-selected", String(!loginSelected));
  clearAuthError();
}

document.querySelector("#login-tab").addEventListener("click", () => switchAuthTab("login"));
document.querySelector("#register-tab").addEventListener("click", () => switchAuthTab("register"));

document.querySelector("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  clearAuthError();
  const data = new FormData(event.currentTarget);
  try {
    const result = await postJson("/api/auth/login", {
      identity: String(data.get("identity")).trim(),
      password: String(data.get("password")),
    });
    updateAuthToken(result);
    event.currentTarget.reset();
    showSignedIn(result.user);
  } catch (error) {
    showAuthError(error.message);
  }
});

document.querySelector("#register-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  clearAuthError();
  const data = new FormData(event.currentTarget);
  try {
    const result = await postJson("/api/auth/register", {
      username: String(data.get("username")).trim(),
      email: String(data.get("email")).trim(),
      password: String(data.get("password")),
    });
    updateAuthToken(result);
    event.currentTarget.reset();
    showSignedIn(result.user);
  } catch (error) {
    showAuthError(error.message);
  }
});

document.querySelector("#logout-button").addEventListener("click", async () => {
  try {
    const result = await apiRequest("/api/auth/logout", { method: "POST" });
    updateAuthToken(result);
    showSignedOut();
    switchAuthTab("login");
  } catch (error) {
    showError(error.message);
  }
});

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
    recurrence: String(formData.get("recurrence") || "") || null,
    tags: String(formData.get("tags") || "")
      .split(",")
      .map((tag) => tag.trim())
      .filter(Boolean),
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
    await loadDashboard(isEditing ? currentPage : 1);
  } catch (error) {
    showError(error.message);
  }
});

document.querySelector("#quick-add-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.querySelector("#quick-add-input");
  const text = input.value.trim();
  if (!text) return;
  try {
    await postJson("/api/tasks/quick", { text });
    input.value = "";
    loadDashboard(1);
  } catch (error) {
    showError(error.message);
  }
});

taskList.addEventListener("change", (event) => {
  if (!event.target.classList.contains("task-select")) return;
  const card = event.target.closest("[data-task-id]");
  if (!card) return;
  const taskId = Number(card.dataset.taskId);
  if (event.target.checked) {
    selectedTaskIds.add(taskId);
  } else {
    selectedTaskIds.delete(taskId);
  }
  updateBulkBar();
});

document.querySelector("#bulk-bar").addEventListener("click", async (event) => {
  if (event.target.id === "bulk-clear") {
    clearTaskSelection();
    return;
  }
  const button = event.target.closest("button[data-bulk-action]");
  if (!button || selectedTaskIds.size === 0) return;
  const action = button.dataset.bulkAction;
  const payload = { task_ids: [...selectedTaskIds], action };
  if (action === "set_priority") {
    payload.priority = button.dataset.bulkPriority || "high";
  }
  try {
    await postJson("/api/tasks/bulk", payload);
    clearTaskSelection();
    loadDashboard(currentPage);
  } catch (error) {
    showError(error.message);
  }
});

document.querySelector("#cancel-edit").addEventListener("click", resetForm);

async function loadTemplates() {
  try {
    const result = await apiRequest("/api/templates");
    templateSelect.replaceChildren();
    appendText(templateSelect, "option", "", "Choose a template…").value = "";
    result.templates.forEach((template) => {
      const option = document.createElement("option");
      option.value = String(template.id);
      option.textContent = template.name;
      templateSelect.append(option);
    });
  } catch (error) {
    showError(error.message);
  }
}

document.querySelector("#save-template").addEventListener("click", async () => {
  const name = window.prompt("Name this task template:");
  if (!name || !name.trim()) return;
  const data = new FormData(taskForm);
  try {
    await postJson("/api/templates", {
      name: name.trim(),
      title: String(data.get("title")).trim(),
      description: String(data.get("description") || "").trim(),
      priority: String(data.get("priority")),
      category: String(data.get("category") || "").trim(),
      recurrence: String(data.get("recurrence") || "") || null,
      tags: String(data.get("tags") || "")
        .split(",")
        .map((tag) => tag.trim())
        .filter(Boolean),
    });
    await loadTemplates();
  } catch (error) {
    showError(error.message);
  }
});

templateSelect.addEventListener("change", async () => {
  if (!templateSelect.value) return;
  try {
    await apiRequest(`/api/templates/${templateSelect.value}/apply`, { method: "POST" });
    templateSelect.value = "";
    await loadDashboard(1);
  } catch (error) {
    showError(error.message);
  }
});

document.querySelector("#import-trigger").addEventListener("click", () => importInput.click());
importInput.addEventListener("change", async () => {
  const file = importInput.files[0];
  if (!file) return;
  try {
    const content = await file.text();
    const isJson = file.name.toLowerCase().endsWith(".json");
    await apiRequest("/api/import", {
      method: "POST",
      headers: { "Content-Type": isJson ? "application/json" : "text/csv" },
      body: content,
    });
    await loadDashboard(1);
  } catch (error) {
    showError(error.message);
  } finally {
    importInput.value = "";
  }
});

document.querySelector("#previous-page").addEventListener("click", () => {
  if (currentPage > 1) loadDashboard(currentPage - 1);
});
document.querySelector("#next-page").addEventListener("click", () => loadDashboard(currentPage + 1));

async function loadShares(task) {
  const result = await apiRequest(`/api/tasks/${task.id}/shares`);
  const list = document.querySelector("#share-list");
  list.replaceChildren();
  if (result.shares.length === 0) appendText(list, "li", "empty-share", "Not shared yet.");
  result.shares.forEach((share) => {
    const item = document.createElement("li");
    const details = document.createElement("span");
    details.textContent = `${share.username} · ${share.permission}`;
    item.append(details);
    const remove = createAction("Remove", "remove-share", "task-action delete");
    remove.dataset.userId = String(share.user_id);
    item.append(remove);
    list.append(item);
  });
}

async function openShareDialog(task) {
  selectedShareTask = task;
  clearShareError();
  document.querySelector("#share-task-title").textContent = task.title;
  document.querySelector("#share-user").value = "";
  document.querySelector("#share-permission").value = "viewer";
  try {
    await loadShares(task);
    shareDialog.showModal();
  } catch (error) {
    showError(error.message);
  }
}

document.querySelector("#share-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!selectedShareTask) return;
  const data = new FormData(event.currentTarget);
  try {
    await postJson(`/api/tasks/${selectedShareTask.id}/shares`, {
      user: String(data.get("user")).trim(),
      permission: String(data.get("permission")),
    });
    event.currentTarget.reset();
    await loadShares(selectedShareTask);
    await loadDashboard();
  } catch (error) {
    showShareError(error.message);
  }
});

document.querySelector("#share-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action='remove-share']");
  if (!button || !selectedShareTask) return;
  try {
    await apiRequest(
      `/api/tasks/${selectedShareTask.id}/shares/${button.dataset.userId}`,
      { method: "DELETE" },
    );
    await loadShares(selectedShareTask);
    await loadDashboard();
  } catch (error) {
    showShareError(error.message);
  }
});

document.querySelector("#close-share").addEventListener("click", () => shareDialog.close());

taskList.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const card = button.closest("[data-task-id]");
  if (!card) return;
  const taskId = Number(card.dataset.taskId);
  const task = currentTasks.find((item) => item.id === taskId);
  if (!task) return;
  clearError();

  if (button.dataset.action === "edit") {
    startEditing(task);
    return;
  }
  if (button.dataset.action === "share") {
    await openShareDialog(task);
    return;
  }
  if (button.dataset.action === "attachments") {
    const panel = card.querySelector(".attachment-list");
    if (panel.hidden) renderAttachmentList(task, panel);
    else panel.hidden = true;
    return;
  }
  if (button.dataset.action === "checklist") {
    const panel = card.querySelector(".checklist-panel");
    if (panel.hidden) await renderChecklist(task, panel);
    else panel.hidden = true;
    return;
  }
  if (button.dataset.action === "add-subtask") {
    const title = window.prompt("Checklist item:");
    if (!title || !title.trim()) return;
    try {
      await postJson(`/api/tasks/${task.id}/subtasks`, { title: title.trim() });
      await renderChecklist(task, card.querySelector(".checklist-panel"));
      await loadDashboard(currentPage);
    } catch (error) {
      showError(error.message);
    }
    return;
  }
  if (button.dataset.action === "toggle-subtask") {
    try {
      await apiRequest(`/api/subtasks/${button.dataset.subtaskId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ completed: button.dataset.completed !== "true" }),
      });
      await renderChecklist(task, card.querySelector(".checklist-panel"));
      await loadDashboard(currentPage);
    } catch (error) {
      showError(error.message);
    }
    return;
  }
  if (button.dataset.action === "delete-subtask") {
    try {
      await apiRequest(`/api/subtasks/${button.dataset.subtaskId}`, { method: "DELETE" });
      await renderChecklist(task, card.querySelector(".checklist-panel"));
      await loadDashboard(currentPage);
    } catch (error) {
      showError(error.message);
    }
    return;
  }
  if (button.dataset.action === "history") {
    await showTaskHistory(task);
    return;
  }
  if (button.dataset.action === "add-attachment") {
    attachmentTaskId = task.id;
    attachmentInput.click();
    return;
  }
  if (button.dataset.action === "delete-attachment") {
    try {
      await apiRequest(`/api/attachments/${button.dataset.attachmentId}`, {
        method: "DELETE",
      });
      renderAttachmentList(task, card.querySelector(".attachment-list"));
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
      await loadDashboard(currentPage);
    } catch (error) {
      showError(error.message);
    }
    return;
  }
  if (button.dataset.action === "delete") {
    if (!window.confirm(`Delete "${task.title}"? This also removes its attachments.`)) return;
    try {
      await apiRequest(`/api/tasks/${taskId}`, { method: "DELETE" });
      await loadDashboard(currentPage);
    } catch (error) {
      showError(error.message);
    }
  }
});

attachmentInput.addEventListener("change", async () => {
  const file = attachmentInput.files[0];
  if (!file || attachmentTaskId === null) return;
  const formData = new FormData();
  formData.append("file", file);
  try {
    await apiRequest(`/api/tasks/${attachmentTaskId}/attachments`, {
      method: "POST",
      body: formData,
    });
    await loadDashboard();
  } catch (error) {
    showError(error.message);
  } finally {
    attachmentInput.value = "";
    attachmentTaskId = null;
  }
});

const notificationsPanel = document.querySelector("#notifications-panel");

async function loadNotifications() {
  try {
    const result = await apiRequest("/api/notifications");
    document.querySelector("#notification-count").textContent = String(result.unread_count);
    const list = document.querySelector("#notification-list");
    list.replaceChildren();
    if (result.notifications.length === 0) {
      appendText(list, "p", "empty-state", "You’re all caught up.");
      return;
    }
    result.notifications.forEach((notification) => {
      const item = document.createElement("article");
      item.className = `notification-item${notification.read ? "" : " is-unread"}`;
      appendText(item, "h3", "", notification.title);
      appendText(item, "p", "", notification.message);
      const dateLabel = new Date(notification.created_at).toLocaleString();
      appendText(item, "time", "", dateLabel);
      if (!notification.read) {
        const markRead = createAction("Mark read", "read-notification");
        markRead.dataset.notificationId = String(notification.id);
        item.append(markRead);
      }
      list.append(item);
    });
  } catch (error) {
    showError(error.message);
  }
}

document.querySelector("#notifications-toggle").addEventListener("click", async () => {
  const isOpen = !notificationsPanel.hidden;
  notificationsPanel.hidden = isOpen;
  document.querySelector("#notifications-toggle").setAttribute("aria-expanded", String(!isOpen));
  if (!isOpen) await loadNotifications();
});
document.querySelector("#close-notifications").addEventListener("click", () => {
  notificationsPanel.hidden = true;
  document.querySelector("#notifications-toggle").setAttribute("aria-expanded", "false");
});

document.querySelector("#notification-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action='read-notification']");
  if (!button) return;
  try {
    await apiRequest(`/api/notifications/${button.dataset.notificationId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ read: true }),
    });
    await loadNotifications();
  } catch (error) {
    showError(error.message);
  }
});

const searchFilters = [
  searchInput,
  titleFilter,
  descriptionFilter,
  sharedUserFilter,
  tagFilter,
];
searchFilters.forEach((input) => {
  input.addEventListener("input", () => {
    window.clearTimeout(filterTimer);
    filterTimer = window.setTimeout(() => loadDashboard(1), 250);
  });
});
[
  statusFilter,
  categoryFilter,
  priorityFilter,
  dueFromFilter,
  dueToFilter,
].forEach((filter) => filter.addEventListener("change", () => loadDashboard(1)));

document.querySelector("#close-history").addEventListener("click", () => {
  historyPanel.hidden = true;
});

document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  const target = event.target;
  const typing = target instanceof HTMLElement
    && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
  if (event.key === "Escape") {
    historyPanel.hidden = true;
    if (shareDialog.open) shareDialog.close();
    return;
  }
  if (typing || authScreen.hidden === false) return;
  if (event.key === "/") {
    event.preventDefault();
    searchInput.focus();
  } else if (event.key.toLowerCase() === "n") {
    event.preventDefault();
    taskForm.elements.title.focus();
  }
});

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const dark = theme === "dark";
  const themeToggle = document.querySelector("#theme-toggle");
  themeToggle.setAttribute("aria-pressed", String(dark));
  document.querySelector("#theme-icon").textContent = dark ? "☀" : "☾";
  document.querySelector("#theme-label").textContent = dark ? "Light mode" : "Dark mode";
}

let savedTheme = null;
try {
  savedTheme =
    window.localStorage.getItem("karken-theme")
    || window.localStorage.getItem("kraken-theme");
} catch (_error) {
  savedTheme = null;
}
applyTheme(savedTheme === "dark" ? "dark" : "light");
document.querySelector("#theme-toggle").addEventListener("click", () => {
  const nextTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(nextTheme);
  try {
    window.localStorage.setItem("karken-theme", nextTheme);
  } catch (_error) {
    showError("Your theme changed, but this browser could not save the preference.");
  }
});

document.querySelector("#today-label").textContent = new Intl.DateTimeFormat(undefined, {
  weekday: "long",
  month: "long",
  day: "numeric",
}).format(new Date());

document.querySelector("#close-notifications").addEventListener("keydown", (event) => {
  if (event.key === "Escape") notificationsPanel.hidden = true;
});

loadAuthState();
