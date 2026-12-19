/*
 * Claude Approve - watch app logic.
 *
 * Target runtime: Chromium 69 (Tizen 5.5 wearable).
 * Deliberately avoids optional chaining, nullish coalescing, class fields,
 * top-level await, flex-gap CSS, and other newer platform features.
 */
(function () {
    "use strict";

    var POLL_INTERVAL_MS = 2000;
    var POLL_TIMEOUT_MS = 5000;
    var DECISION_TIMEOUT_MS = 5000;
    var REQUEST_TTL_SECONDS = 120;
    var FEEDBACK_MS = 1000;
    var ERROR_TOAST_MS = 2500;
    var ROTARY_SCROLL_PX = 44;

    var els = {};
    var state = {
        requests: [],
        currentId: null,
        knownIds: Object.create(null),
        unannounced: Object.create(null),
        decidedIds: Object.create(null),
        online: null,
        pollInFlight: false,
        busy: false,
        flashActive: false,
        expiryPolledFor: null,
        pollTimer: null,
        countdownTimer: null,
        flashTimer: null,
        errorTimer: null
    };

    /* ------------------------------------------------------------- helpers */

    function cacheElements() {
        els.idleScreen = document.getElementById("idle-screen");
        els.requestScreen = document.getElementById("request-screen");
        els.statusDot = document.getElementById("status-dot");
        els.statusText = document.getElementById("status-text");
        els.lastPoll = document.getElementById("last-poll");
        els.counter = document.getElementById("counter");
        els.countdown = document.getElementById("countdown");
        els.toolName = document.getElementById("tool-name");
        els.summaryBox = document.getElementById("summary-box");
        els.summary = document.getElementById("summary");
        els.cwd = document.getElementById("cwd");
        els.denyBtn = document.getElementById("deny-btn");
        els.approveBtn = document.getElementById("approve-btn");
        els.feedback = document.getElementById("feedback");
        els.feedbackIcon = document.getElementById("feedback-icon");
        els.feedbackText = document.getElementById("feedback-text");
        els.errorToast = document.getElementById("error-toast");
        els.errorText = document.getElementById("error-text");
    }

    function apiUrl(path) {
        return String(RELAY_URL).replace(/\/+$/, "") + path;
    }

    function apiHeaders(hasJsonBody) {
        var headers = { "X-Token": TOKEN };
        if (hasJsonBody) {
            headers["Content-Type"] = "application/json";
        }
        return headers;
    }

    function pad2(value) {
        return value < 10 ? "0" + value : String(value);
    }

    function formatClock(date) {
        return pad2(date.getHours()) + ":" + pad2(date.getMinutes()) + ":" + pad2(date.getSeconds());
    }

    function markPollTime() {
        if (els.lastPoll) {
            els.lastPoll.textContent = formatClock(new Date());
        }
    }

    function setOnline(isOnline, message) {
        state.online = isOnline;
        if (els.statusDot) {
            els.statusDot.className = isOnline ? "status-dot online" : "status-dot offline";
        }
        if (els.statusText) {
            els.statusText.textContent = message;
        }
    }

    function basename(path) {
        if (typeof path !== "string" || !path) {
            return "unknown";
        }
        var trimmed = path.replace(/[\\/]+$/, "");
        if (!trimmed) {
            return path.charAt(0) === "\\" ? "\\" : "/";
        }
        var parts = trimmed.split(/[\\/]/);
        var last = parts[parts.length - 1];
        return last || path;
    }

    function findRequestById(id) {
        for (var i = 0; i < state.requests.length; i++) {
            if (state.requests[i].id === id) {
                return state.requests[i];
            }
        }
        return null;
    }

    function findRequestIndex(id) {
        for (var i = 0; i < state.requests.length; i++) {
            if (state.requests[i].id === id) {
                return i;
            }
        }
        return -1;
    }

    function removeLocalRequest(id) {
        var kept = [];
        for (var i = 0; i < state.requests.length; i++) {
            if (state.requests[i].id !== id) {
                kept.push(state.requests[i]);
            }
        }
        state.requests = kept;
    }

    function normalizeRequests(raw) {
        if (!Array.isArray(raw)) {
            return null;
        }
        var result = [];
        for (var i = 0; i < raw.length; i++) {
            var item = raw[i];
            if (!item || typeof item !== "object") {
                continue;
            }
            if (typeof item.id !== "string" || !item.id) {
                continue;
            }
            var createdAt = Number(item.created_at);
            if (!isFinite(createdAt)) {
                createdAt = Date.now() / 1000;
            }
            result.push({
                id: item.id,
                tool_name: typeof item.tool_name === "string" ? item.tool_name : "Tool",
                summary: typeof item.summary === "string" ? item.summary : "",
                cwd: typeof item.cwd === "string" ? item.cwd : "",
                created_at: createdAt
            });
        }
        return result;
    }

    /*
     * Fetch JSON with a hard timeout. Uses AbortController when available and
     * falls back to a setTimeout rejection when AbortController is missing
     * (the late fetch result is then ignored).
     */
    function fetchJSON(url, options, timeoutMs) {
        return new Promise(function (resolve, reject) {
            var done = false;
            var timer = null;
            var controller = null;
            var opts = {};
            var key;

            for (key in options) {
                if (Object.prototype.hasOwnProperty.call(options, key)) {
                    opts[key] = options[key];
                }
            }

            function finish(callback, value) {
                if (done) {
                    return;
                }
                done = true;
                if (timer !== null) {
                    clearTimeout(timer);
                    timer = null;
                }
                callback(value);
            }

            if (typeof fetch !== "function") {
                finish(reject, new Error("fetch is not available"));
                return;
            }

            if (typeof AbortController !== "undefined") {
                try {
                    controller = new AbortController();
                    opts.signal = controller.signal;
                } catch (e) {
                    controller = null;
                }
            }

            timer = setTimeout(function () {
                if (controller) {
                    try {
                        controller.abort();
                    } catch (e) {
                        /* ignore abort errors */
                    }
                }
                finish(reject, new Error("Request timed out"));
            }, timeoutMs);

            var fetchPromise;
            try {
                fetchPromise = fetch(url, opts);
            } catch (syncError) {
                finish(reject, syncError);
                return;
            }

            fetchPromise.then(function (response) {
                var textPromise;
                try {
                    textPromise = response.text();
                } catch (textError) {
                    finish(reject, textError);
                    return;
                }

                textPromise.then(function (text) {
                    var data = null;
                    if (text) {
                        try {
                            data = JSON.parse(text);
                        } catch (parseError) {
                            data = null;
                        }
                    }
                    finish(resolve, {
                        ok: response.ok,
                        status: response.status,
                        data: data
                    });
                }, function (bodyError) {
                    finish(reject, bodyError);
                });
            }, function (networkError) {
                finish(reject, networkError);
            });
        });
    }

    /* ---------------------------------------------------------------- views */

    function setButtonsDisabled(disabled) {
        els.approveBtn.disabled = !!disabled;
        els.denyBtn.disabled = !!disabled;
    }

    function showIdle() {
        els.requestScreen.classList.add("hidden");
        els.idleScreen.classList.remove("hidden");
    }

    function showRequest(request, newSelection) {
        els.idleScreen.classList.add("hidden");
        els.requestScreen.classList.remove("hidden");

        els.toolName.textContent = request.tool_name;
        els.summary.textContent = request.summary;
        els.cwd.textContent = basename(request.cwd);
        els.cwd.title = request.cwd || "";

        if (newSelection) {
            els.summaryBox.scrollTop = 0;
        }

        var index = findRequestIndex(request.id);
        var total = state.requests.length;
        if (total > 1 && index >= 0) {
            els.counter.textContent = (index + 1) + " of " + total;
            els.counter.classList.remove("hidden");
        } else {
            els.counter.classList.add("hidden");
        }

        setButtonsDisabled(state.busy);
        updateCountdown();
    }

    function updateCountdown() {
        if (!state.currentId) {
            return;
        }
        var request = findRequestById(state.currentId);
        if (!request) {
            return;
        }

        var nowSeconds = Date.now() / 1000;
        var remaining = Math.ceil((request.created_at + REQUEST_TTL_SECONDS) - nowSeconds);
        if (remaining < 0) {
            remaining = 0;
        }
        if (remaining > REQUEST_TTL_SECONDS) {
            remaining = REQUEST_TTL_SECONDS;
        }

        els.countdown.textContent = remaining + "s left";
        if (remaining <= 10) {
            els.countdown.classList.add("urgent");
        } else {
            els.countdown.classList.remove("urgent");
        }

        // Let the server decide expiry; poll once when the local countdown
        // reaches zero so a clock skew cannot loop forever.
        if (remaining <= 0 && state.expiryPolledFor !== request.id) {
            state.expiryPolledFor = request.id;
            pollOnce();
        }
    }

    function showFeedback(label, decision) {
        els.feedbackIcon.textContent = decision === "allow" ? "\u2713" : "\u2715";
        els.feedbackText.textContent = label;
        els.feedback.className = "feedback " + (decision === "allow" ? "feedback-allow" : "feedback-deny");
    }

    function hideFeedback() {
        els.feedback.className = "feedback hidden";
    }

    function showError(message) {
        els.errorText.textContent = message;
        els.errorToast.classList.remove("hidden");
        if (state.errorTimer !== null) {
            clearTimeout(state.errorTimer);
        }
        state.errorTimer = setTimeout(function () {
            state.errorTimer = null;
            els.errorToast.classList.add("hidden");
        }, ERROR_TOAST_MS);
    }

    function hideError() {
        if (state.errorTimer !== null) {
            clearTimeout(state.errorTimer);
            state.errorTimer = null;
        }
        els.errorToast.classList.add("hidden");
    }

    function pulseWatch() {
        try {
            if (navigator && typeof navigator.vibrate === "function") {
                navigator.vibrate([200, 100, 200]);
            }
        } catch (e) {
            /* vibration is optional */
        }
        try {
            if (typeof tizen !== "undefined" && tizen.power && typeof tizen.power.turnScreenOn === "function") {
                tizen.power.turnScreenOn();
            }
        } catch (e) {
            /* Tizen Power API is absent in a desktop browser */
        }
    }

    /* ---------------------------------------------------------- state sync */

    function applyPending(requests) {
        var filtered = [];
        var i;
        for (i = 0; i < requests.length; i++) {
            if (!state.decidedIds[requests[i].id]) {
                filtered.push(requests[i]);
            }
        }

        var nextKnown = Object.create(null);
        for (i = 0; i < filtered.length; i++) {
            var id = filtered[i].id;
            nextKnown[id] = true;
            if (!state.knownIds[id]) {
                state.unannounced[id] = true;
            }
        }
        state.knownIds = nextKnown;
        state.requests = filtered;

        if (!state.busy) {
            reconcile();
        }
    }

    function reconcile() {
        var previousId = state.currentId;
        var next = null;

        if (previousId) {
            next = findRequestById(previousId);
        }
        if (!next && state.requests.length > 0) {
            next = state.requests[0];
        }

        var hadUnannounced = false;
        for (var i = 0; i < state.requests.length; i++) {
            if (state.unannounced[state.requests[i].id]) {
                hadUnannounced = true;
                break;
            }
        }
        state.unannounced = Object.create(null);

        if (!next) {
            state.currentId = null;
            state.expiryPolledFor = null;
            showIdle();
            return;
        }

        var activeChanged = next.id !== previousId;
        state.currentId = next.id;
        if (activeChanged) {
            state.expiryPolledFor = null;
        }

        showRequest(next, activeChanged);

        // Vibrate once when a request first appears, when a new one joins the
        // queue, or when the next request becomes the active one.
        if (activeChanged || hadUnannounced) {
            pulseWatch();
        }
    }

    function pollOnce() {
        if (typeof RELAY_URL === "undefined" || typeof TOKEN === "undefined") {
            setOnline(false, "Missing js/config.js");
            return;
        }
        if (state.pollInFlight) {
            return;
        }
        state.pollInFlight = true;

        var requestPromise;
        try {
            requestPromise = fetchJSON(apiUrl("/requests/pending"), {
                method: "GET",
                headers: apiHeaders(false),
                cache: "no-store"
            }, POLL_TIMEOUT_MS);
        } catch (syncError) {
            state.pollInFlight = false;
            markPollTime();
            setOnline(false, "Configuration error");
            return;
        }

        requestPromise.then(function (result) {
            state.pollInFlight = false;
            markPollTime();

            if (!result.ok) {
                if (result.status === 401) {
                    setOnline(false, "Token rejected");
                } else {
                    setOnline(false, "Relay error " + result.status);
                }
                return;
            }

            var data = result.data;
            if (!data || !Array.isArray(data.requests)) {
                setOnline(false, "Bad relay response");
                return;
            }
            var requests = normalizeRequests(data.requests);
            if (requests === null) {
                setOnline(false, "Bad relay response");
                return;
            }

            setOnline(true, "Relay connected");
            applyPending(requests);
        }, function (networkError) {
            state.pollInFlight = false;
            markPollTime();
            setOnline(false, "Relay unreachable");
        });
    }

    /* ------------------------------------------------------------- decisions */

    function handleDecisionSuccess(targetId, decision) {
        // Never let a stale in-flight pending poll resurrect this request.
        state.decidedIds[targetId] = true;
        removeLocalRequest(targetId);

        // Hide the request underneath the flash so no countdown or button is
        // active; reconcile() picks the next request after the 1 s flash.
        state.currentId = null;
        state.expiryPolledFor = null;
        state.flashActive = true;
        setButtonsDisabled(true);
        showFeedback(decision === "allow" ? "Approved" : "Denied", decision);

        state.flashTimer = setTimeout(function () {
            state.flashTimer = null;
            hideFeedback();
            state.flashActive = false;
            state.busy = false;
            reconcile();
            pollOnce();
        }, FEEDBACK_MS);
    }

    function handleDecisionFailure(targetId, status, data) {
        state.busy = false;
        state.flashActive = false;
        state.errorText.textContent = "";

        var message = "Decision failed";
        if (status === 0) {
            message = "Relay unreachable";
        } else if (status === 401) {
            message = "Token rejected";
        } else if (status === 404) {
            message = "Request no longer exists";
        } else if (status === 409) {
            message = "Request expired or already decided";
        } else if (status > 0) {
            message = "Relay error " + status;
        }

        // 404/409 mean the relay no longer considers this request actionable:
        // drop it locally and move on immediately.
        if (status === 404 || status === 409) {
            state.decidedIds[targetId] = true;
            removeLocalRequest(targetId);
            if (state.currentId === targetId) {
                state.currentId = null;
                state.expiryPolledFor = null;
            }
        }

        setButtonsDisabled(false);
        showError(message);
        reconcile();
        pollOnce();
    }

    function sendDecision(decision) {
        if (state.busy || !state.currentId) {
            return;
        }
        var targetId = state.currentId;
        state.busy = true;
        setButtonsDisabled(true);
        hideError();

        var requestPromise;
        try {
            requestPromise = fetchJSON(apiUrl("/requests/" + encodeURIComponent(targetId) + "/decision"), {
                method: "POST",
                headers: apiHeaders(true),
                body: JSON.stringify({ decision: decision }),
                cache: "no-store"
            }, DECISION_TIMEOUT_MS);
        } catch (syncError) {
            handleDecisionFailure(targetId, 0, null);
            return;
        }

        requestPromise.then(function (result) {
            if (result && result.ok && result.data && result.data.ok === true) {
                handleDecisionSuccess(targetId, decision);
            } else {
                handleDecisionFailure(targetId, result ? result.status : 0, result ? result.data : null);
            }
        }, function (networkError) {
            handleDecisionFailure(targetId, 0, null);
        });
    }

    /* --------------------------------------------------------------- events */

    function handleRotary(event) {
        if (!event || !event.detail) {
            return;
        }
        if (els.requestScreen.classList.contains("hidden")) {
            return;
        }
        var direction = event.detail.direction;
        if (direction === "CW") {
            els.summaryBox.scrollTop = els.summaryBox.scrollTop + ROTARY_SCROLL_PX;
        } else if (direction === "CCW") {
            els.summaryBox.scrollTop = els.summaryBox.scrollTop - ROTARY_SCROLL_PX;
        }
    }

    function handleHwKey(event) {
        if (!event || event.keyName !== "back") {
            return;
        }
        try {
            if (typeof tizen !== "undefined" && tizen.application && typeof tizen.application.getCurrentApplication === "function") {
                tizen.application.getCurrentApplication().exit();
            }
        } catch (e) {
            /* no Tizen Application API in a desktop browser */
        }
    }

    function bindEvents() {
        els.approveBtn.addEventListener("click", function () {
            sendDecision("allow");
        });
        els.denyBtn.addEventListener("click", function () {
            sendDecision("deny");
        });
        window.addEventListener("rotarydetent", handleRotary);
        window.addEventListener("tizenhwkey", handleHwKey);
        document.addEventListener("visibilitychange", function () {
            if (!document.hidden) {
                pollOnce();
            }
        });
    }

    function init() {
        cacheElements();
        bindEvents();
        showIdle();

        if (typeof RELAY_URL === "undefined" || typeof TOKEN === "undefined") {
            setOnline(false, "Missing js/config.js");
            return;
        }

        setOnline(false, "Connecting...");
        state.pollTimer = setInterval(pollOnce, POLL_INTERVAL_MS);
        state.countdownTimer = setInterval(updateCountdown, 500);
        pollOnce();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
}());
