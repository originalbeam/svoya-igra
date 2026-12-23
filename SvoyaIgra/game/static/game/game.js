const game = document.getElementById("game");
const role = game.dataset.role;
const teamId = Number(game.dataset.teamId);

const timer = document.getElementById("timer");
const statusText = document.getElementById("status");
const roundNumber = document.getElementById("round-number");
const roundPointsDisplay = document.getElementById("round-points-display");
const progress = document.getElementById("progress");
const winnerBox = document.getElementById("winner-box");
const winnerLabel = document.getElementById("winner-label");
const winnerName = document.getElementById("winner-name");
const teamNameEl = document.getElementById("team-name");
const answerButton = document.getElementById("answer-button");
const answerHint = document.getElementById("answer-hint");
const startButton = document.getElementById("start-button");
const resetButton = document.getElementById("reset-button");
const resetGameButton = document.getElementById("reset-game-button");
const judgeControls = document.getElementById("judge-controls");
const judgeCorrectButton = document.getElementById("judge-correct");
const judgeWrongButton = document.getElementById("judge-wrong");
const roundPointsInput = document.getElementById("round-points");
const presetButtons = Array.from(document.querySelectorAll(".preset-btn"));
const teamsList = document.getElementById("teams-list");
const teamCount = document.getElementById("team-count");
const leaderboardList = document.getElementById("leaderboard-list");
const csrf = document.querySelector("[name=csrfmiddlewaretoken]").value;

const editModal = document.getElementById("edit-team-modal");
const editForm = document.getElementById("edit-team-form");
const editNameInput = document.getElementById("edit-team-name");
const editMembersInput = document.getElementById("edit-team-members");
const editErrorBox = document.getElementById("edit-team-error");
const editSaveButton = document.getElementById("edit-team-save");
const editCancelButton = document.getElementById("edit-team-cancel");
const editCloseButton = document.getElementById("edit-team-close");

let state = "waiting";
let round = 0;
let roundPoints = 100;
let duration = 15;
let frozenTime = 15;
let deadline = 0;
let attemptedTeamIds = [];
let answerPending = false;
let hostPending = false;
let teamsSignature = "";
let leaderboardSignature = "";
let editingTeamId = null;
let pointsInitialized = false;

let socket = null;
let connected = false;
let shouldReconnect = true;
let reconnectDelay = 500;
let reconnectTimer = null;

function formatScore(score) {
    return score < 0 ? `−${Math.abs(score)}` : String(score);
}

function formatPointsLabel(n) {
    const abs = Math.abs(n) % 100;
    const last = abs % 10;
    if (abs > 10 && abs < 20) return `${n} баллов`;
    if (last === 1) return `${n} балл`;
    if (last >= 2 && last <= 4) return `${n} балла`;
    return `${n} баллов`;
}

function syncPresetHighlight() {
    if (!roundPointsInput || !presetButtons.length) return;
    const current = roundPointsInput.value.trim();
    presetButtons.forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.points === current);
    });
}

async function post(url, data = {}) {
    const response = await fetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers: {
            "X-CSRFToken": csrf,
            "Content-Type":
                "application/x-www-form-urlencoded;charset=UTF-8",
        },
        body: new URLSearchParams(data),
    });

    if (response.status === 403) {
        shouldReconnect = false;
        window.location.href = "/";
        throw new Error("Нет доступа.");
    }

    const result = await response.json();

    if (!response.ok) {
        throw new Error(result.error || "Ошибка сервера.");
    }

    return result;
}

function sendSocketMessage(payload) {
    if (!socket || socket.readyState !== WebSocket.OPEN) {
        return false;
    }
    socket.send(JSON.stringify(payload));
    return true;
}

function syncButtons() {
    const remaining =
        state === "running"
            ? Math.max(0, (deadline - performance.now()) / 1000)
            : frozenTime;
    const alreadyAttempted = attemptedTeamIds.includes(teamId);

    if (answerButton) {
        answerButton.disabled =
            !connected ||
            state !== "running" ||
            remaining <= 0 ||
            alreadyAttempted ||
            answerPending;
    }

    const roundLocked = state === "running" || state === "answered";

    if (startButton) {
        startButton.disabled = !connected || roundLocked || hostPending;
        startButton.textContent =
            round > 0 ? "Начать следующий раунд" : "Начать раунд";
    }

    if (roundPointsInput) {
        roundPointsInput.disabled = !connected || roundLocked || hostPending;
    }

    presetButtons.forEach((btn) => {
        btn.disabled = !connected || roundLocked || hostPending;
    });

    if (judgeControls) {
        const showJudge = state === "answered";
        judgeControls.hidden = !showJudge;

        if (judgeCorrectButton) {
            judgeCorrectButton.textContent = `Правильно (+${roundPoints})`;
            judgeCorrectButton.disabled =
                !connected || !showJudge || hostPending;
        }
        if (judgeWrongButton) {
            judgeWrongButton.textContent = `Неправильно (−${roundPoints})`;
            judgeWrongButton.disabled =
                !connected || !showJudge || hostPending;
        }
    }

    if (resetButton) {
        resetButton.disabled = !connected || hostPending;
    }

    if (resetGameButton) {
        resetGameButton.disabled = !connected || hostPending;
    }
}

function updateTimer() {
    let remaining = frozenTime;

    if (state === "running") {
        remaining = Math.max(0, (deadline - performance.now()) / 1000);
    }

    remaining = Math.min(duration, remaining);
    const isDanger = state === "running" && remaining <= 5;

    timer.textContent = Math.ceil(remaining);
    progress.style.width = `${(remaining / duration) * 100}%`;
    timer.classList.toggle("danger", isDanger);
    progress.classList.toggle("danger", isDanger);

    if (answerButton && remaining <= 0) {
        answerButton.disabled = true;
    }
}

function updateOwnTeam(team) {
    if (!team || !team.name) return;
    if (teamNameEl) {
        teamNameEl.textContent = team.name;
    }
    document.title = `${team.name} — Своя игра`;
}

function openEditModal(team) {
    if (!editModal) return;
    editingTeamId = team.id;
    editNameInput.value = team.name;
    editMembersInput.value = team.members;
    editErrorBox.hidden = true;
    editErrorBox.textContent = "";
    editSaveButton.disabled = false;
    editModal.showModal();
    editNameInput.focus();
}

function closeEditModal() {
    if (!editModal || !editModal.open) return;
    editingTeamId = null;
    editModal.close();
}

async function handleDeleteTeam(team, button) {
    if (
        !confirm(
            `Удалить команду «${team.name}» из базы данных? Это действие нельзя отменить.`
        )
    ) {
        return;
    }

    button.disabled = true;
    try {
        await post(`/api/teams/${team.id}/delete/`);
    } catch (error) {
        alert(error.message);
        button.disabled = false;
    }
}

function renderTeams(teams, winner) {
    if (!teamsList || !Array.isArray(teams)) return;

    const signature = JSON.stringify([teams, winner?.id]);
    if (signature === teamsSignature) return;
    teamsSignature = signature;

    teamsList.replaceChildren();
    teamCount.textContent = teams.length;

    if (!teams.length) {
        const text = document.createElement("p");
        text.className = "muted";
        text.textContent = "Пока нет зарегистрированных команд.";
        teamsList.appendChild(text);
        return;
    }

    teams.forEach((team) => {
        const item = document.createElement("div");
        item.className = "team-item";
        item.style.setProperty("--team-color", team.color);

        if (winner && winner.id === team.id) {
            item.classList.add("winning");
        }

        const header = document.createElement("div");
        header.className = "team-item-header";

        const titleWrap = document.createElement("div");
        titleWrap.className = "team-title-wrap";

        const name = document.createElement("h3");
        name.textContent = team.name;

        const score = document.createElement("span");
        score.className = "team-score";
        if (team.score < 0) {
            score.classList.add("negative");
        }
        score.textContent = formatScore(team.score);

        titleWrap.append(name, score);

        const actions = document.createElement("div");
        actions.className = "team-actions";

        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "team-action-btn";
        editBtn.textContent = "Изменить";
        editBtn.addEventListener("click", () => openEditModal(team));

        const deleteBtn = document.createElement("button");
        deleteBtn.type = "button";
        deleteBtn.className = "team-action-btn danger";
        deleteBtn.textContent = "Удалить";
        deleteBtn.addEventListener("click", () =>
            handleDeleteTeam(team, deleteBtn)
        );

        actions.append(editBtn, deleteBtn);
        header.append(titleWrap, actions);

        const members = document.createElement("p");
        members.textContent = team.members;

        item.append(header, members);
        teamsList.appendChild(item);
    });
}

function renderLeaderboard(leaderboard) {
    if (!leaderboardList || !Array.isArray(leaderboard)) return;

    const signature = JSON.stringify(leaderboard);
    if (signature === leaderboardSignature) return;
    leaderboardSignature = signature;

    leaderboardList.replaceChildren();

    if (!leaderboard.length) {
        const empty = document.createElement("p");
        empty.className = "muted";
        empty.textContent = "Пока нет команд.";
        leaderboardList.appendChild(empty);
        return;
    }

    leaderboard.forEach((entry, index) => {
        const row = document.createElement("div");
        row.className = "leaderboard-row";
        if (role === "team" && entry.id === teamId) {
            row.classList.add("is-self");
        }

        const left = document.createElement("div");
        left.className = "leaderboard-left";

        const rank = document.createElement("span");
        rank.className = "leaderboard-rank";
        rank.textContent = String(index + 1);

        const dot = document.createElement("span");
        dot.className = "dot";
        dot.style.setProperty("--team-color", entry.color);

        const name = document.createElement("span");
        name.className = "leaderboard-name";
        name.textContent = entry.name;

        left.append(rank, dot, name);

        if (role === "team" && entry.id === teamId) {
            const selfTag = document.createElement("span");
            selfTag.className = "self-tag";
            selfTag.textContent = "вы";
            left.appendChild(selfTag);
        }

        const score = document.createElement("span");
        score.className = "leaderboard-score";
        if (entry.score < 0) {
            score.classList.add("negative");
        }
        score.textContent = formatScore(entry.score);

        row.append(left, score);
        leaderboardList.appendChild(row);
    });
}

function render(data) {
    state = data.state;
    round = data.round_number;
    roundPoints = data.round_points ?? 100;
    duration = data.duration;
    frozenTime = data.remaining;
    deadline = performance.now() + data.remaining * 1000;
    attemptedTeamIds = Array.isArray(data.attempted_team_ids)
        ? data.attempted_team_ids
        : [];

    if (roundPointsInput && !pointsInitialized) {
        roundPointsInput.value = roundPoints;
        pointsInitialized = true;
        syncPresetHighlight();
    }

    roundNumber.textContent = round;
    if (roundPointsDisplay) {
        if (round > 0) {
            roundPointsDisplay.hidden = false;
            roundPointsDisplay.textContent = `· ${formatPointsLabel(roundPoints)}`;
        } else {
            roundPointsDisplay.hidden = true;
        }
    }

    winnerBox.hidden = !data.winner;

    if (data.winner) {
        winnerName.textContent = data.winner.name;
        winnerBox.style.setProperty("--winner-color", data.winner.color);
        if (winnerLabel) {
            if (state === "correct") {
                winnerLabel.textContent = `Верный ответ (+${roundPoints})`;
            } else {
                winnerLabel.textContent =
                    role === "host" ? "Отвечает команда" : "Право ответа";
            }
        }
    }

    const alreadyAttempted = attemptedTeamIds.includes(teamId);

    if (state === "waiting") {
        statusText.textContent =
            role === "host"
                ? "Игра готова к запуску"
                : "Ожидание начала игры...";
    } else if (state === "running") {
        if (role === "host") {
            statusText.textContent = "Ожидание ответа команд";
        } else {
            statusText.textContent = alreadyAttempted
                ? "Вы уже отвечали в этом раунде"
                : "Можно отвечать!";
        }
    } else if (state === "answered") {
        if (role === "host") {
            statusText.textContent = "Оцените ответ команды";
        } else {
            statusText.textContent =
                data.winner?.id === teamId
                    ? "Вы нажали первыми!"
                    : "Таймер остановлен";
        }
    } else if (state === "correct") {
        if (role === "team" && data.winner?.id === teamId) {
            statusText.textContent = `Ответ верный! +${formatPointsLabel(roundPoints)}`;
        } else {
            statusText.textContent = `Засчитан верный ответ (+${roundPoints})`;
        }
    } else {
        statusText.textContent = data.all_attempted
            ? "Никто не дал правильный ответ"
            : "Время вышло! Нет ответа.";
    }

    if (answerHint) {
        answerHint.textContent =
            state === "running" && alreadyAttempted
                ? "Вы уже использовали попытку в этом раунде. Ожидайте следующего раунда."
                : "Нажмите кнопку первым, чтобы получить право ответа.";
    }

    syncButtons();

    if (role === "host" && "teams" in data) {
        renderTeams(data.teams, data.winner);
    }

    if ("leaderboard" in data) {
        renderLeaderboard(data.leaderboard);
    }

    updateTimer();
}

function connectSocket() {
    if (!shouldReconnect) return;
    if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
    }
    if (
        socket &&
        (socket.readyState === WebSocket.OPEN ||
            socket.readyState === WebSocket.CONNECTING)
    ) {
        return;
    }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${protocol}//${window.location.host}/ws/game/`;
    const ws = new WebSocket(url);
    socket = ws;

    ws.addEventListener("open", () => {
        connected = true;
        reconnectDelay = 500;
        syncButtons();
    });

    ws.addEventListener("message", (event) => {
        let message;
        try {
            message = JSON.parse(event.data);
        } catch {
            return;
        }

        if (message.type === "state_update") {
            answerPending = false;
            hostPending = false;
            if (message.team) {
                updateOwnTeam(message.team);
            }
            if (message.data) {
                render(message.data);
            }
        } else if (message.type === "answer_result") {
            answerPending = false;
            if (message.success && navigator.vibrate) {
                navigator.vibrate(200);
            }
            syncButtons();
        } else if (message.type === "team_updated") {
            updateOwnTeam(message.team);
        } else if (message.type === "team_deleted") {
            shouldReconnect = false;
            window.location.href = "/";
        } else if (message.type === "error") {
            answerPending = false;
            hostPending = false;
            syncButtons();
            if (message.message) {
                alert(message.message);
            }
        }
    });

    ws.addEventListener("close", (event) => {
        if (socket !== ws) return;
        connected = false;
        answerPending = false;
        hostPending = false;

        if (event.code === 4003) {
            shouldReconnect = false;
            window.location.href = "/";
            return;
        }

        statusText.textContent = "Нет связи с сервером...";
        syncButtons();

        if (shouldReconnect) {
            reconnectTimer = setTimeout(connectSocket, reconnectDelay);
            reconnectDelay = Math.min(reconnectDelay * 2, 5000);
        }
    });

    ws.addEventListener("error", () => {
        if (ws.readyState === WebSocket.OPEN) {
            ws.close();
        }
    });
}

if (answerButton) {
    answerButton.addEventListener("click", () => {
        if (
            answerPending ||
            !connected ||
            state !== "running" ||
            attemptedTeamIds.includes(teamId)
        ) {
            return;
        }

        answerPending = true;
        answerButton.disabled = true;

        if (!sendSocketMessage({ type: "answer", round_number: round })) {
            answerPending = false;
            syncButtons();
        }
    });
}

if (roundPointsInput) {
    roundPointsInput.addEventListener("input", syncPresetHighlight);
    presetButtons.forEach((btn) => {
        btn.addEventListener("click", () => {
            roundPointsInput.value = btn.dataset.points;
            syncPresetHighlight();
        });
    });
    syncPresetHighlight();
}

if (startButton) {
    startButton.addEventListener("click", () => {
        if (
            hostPending ||
            !connected ||
            state === "running" ||
            state === "answered"
        ) {
            return;
        }

        const points = roundPointsInput
            ? Number.parseInt(roundPointsInput.value, 10)
            : 100;
        if (!Number.isInteger(points) || points < 1 || points > 100000) {
            alert("Укажите корректное количество баллов (от 1 до 100000).");
            if (roundPointsInput) roundPointsInput.focus();
            return;
        }

        hostPending = true;
        syncButtons();

        if (!sendSocketMessage({ type: "start", points })) {
            hostPending = false;
            syncButtons();
        }
    });
}

if (judgeCorrectButton) {
    judgeCorrectButton.addEventListener("click", () => {
        if (hostPending || !connected || state !== "answered") return;
        hostPending = true;
        syncButtons();

        if (!sendSocketMessage({ type: "judge", correct: true })) {
            hostPending = false;
            syncButtons();
        }
    });
}

if (judgeWrongButton) {
    judgeWrongButton.addEventListener("click", () => {
        if (hostPending || !connected || state !== "answered") return;
        hostPending = true;
        syncButtons();

        if (!sendSocketMessage({ type: "judge", correct: false })) {
            hostPending = false;
            syncButtons();
        }
    });
}

if (resetButton) {
    resetButton.addEventListener("click", () => {
        if (hostPending || !connected) return;
        if (!confirm("Сбросить текущий раунд?")) return;

        hostPending = true;
        syncButtons();

        if (!sendSocketMessage({ type: "reset" })) {
            hostPending = false;
            syncButtons();
        }
    });
}

if (resetGameButton) {
    resetGameButton.addEventListener("click", () => {
        if (hostPending || !connected) return;
        if (
            !confirm(
                "Полностью сбросить игру? Счётчик раундов обнулится, а все команды будут удалены из базы данных."
            )
        ) {
            return;
        }

        hostPending = true;
        syncButtons();

        if (!sendSocketMessage({ type: "reset_game" })) {
            hostPending = false;
            syncButtons();
        }
    });
}

if (editForm) {
    editForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!editingTeamId) return;

        editSaveButton.disabled = true;
        editErrorBox.hidden = true;
        editErrorBox.textContent = "";

        try {
            await post(`/api/teams/${editingTeamId}/update/`, {
                name: editNameInput.value.trim(),
                members: editMembersInput.value.trim(),
            });
            closeEditModal();
        } catch (error) {
            editErrorBox.textContent = error.message;
            editErrorBox.hidden = false;
            editSaveButton.disabled = false;
        }
    });

    editCancelButton.addEventListener("click", closeEditModal);
    editCloseButton.addEventListener("click", closeEditModal);
    editModal.addEventListener("click", (event) => {
        if (event.target === editModal) {
            closeEditModal();
        }
    });
}

connectSocket();
setInterval(updateTimer, 50);

document.addEventListener("visibilitychange", () => {
    if (!document.hidden && shouldReconnect) {
        reconnectDelay = 500;
        connectSocket();
    }
});

window.addEventListener("online", () => {
    if (shouldReconnect) {
        reconnectDelay = 500;
        connectSocket();
    }
});
