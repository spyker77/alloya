/**
 * Reference VoxEngine scenario for Alloya AI voice agent integration.
 *
 * This scenario runs in Voximplant's cloud and bridges a phone call to our
 * backend WebSocket server.  It implements the JSON envelope protocol
 * documented at ``backend/src/handlers/call_helpers/telephony/voximplant_provider.py``.
 *
 * Two flows:
 *   - INBOUND: triggered by AppEvents.CallAlerting. Scenario POSTs JSON
 *     ``{caller, called, session_id}`` (HMAC-signed) to
 *     ``${ALLOYA_API_URL}/webhook/call/scenario``, receives
 *     ``{call_id, ws_url}`` back, and opens the WS to ``ws_url``.
 *   - OUTBOUND: triggered by VoxEngine.customData() containing
 *     ``{called_number, ws_url, call_id, outgoing_number}`` already
 *     materialised by the backend, dials PSTN, opens the WS.
 *
 * WebSocket protocol (see voximplant_provider.py):
 *   VoxEngine → server: {event: "start", stream_id, call_id, caller, called, direction}
 *                       {media: {payload: <b64>}}
 *                       {event: "stop"|"dtmf"|"mark", …}
 *   server → VoxEngine: {event: "media", media: {payload: <b64>}}
 *                       {event: "mark"|"clear", …}
 *
 * Deployment notes:
 *   1. Replace ``ALLOYA_API_URL`` and ``WEBHOOK_SECRET`` with the values
 *      from your Voximplant application config (use Application
 *      Properties, never inline secrets in committed scenarios).
 *   2. Bind this scenario to an inbound rule on each rented DID.
 *   3. The HMAC secret here MUST match ``VOXIMPLANT_WEBHOOK_SECRET`` on
 *      the backend; scenarios sent without (or with the wrong) signature
 *      get a 401.
 *
 * @see https://voximplant.com/docs/references/voxengine/websocket
 * @see https://voximplant.com/docs/references/voxengine/voxengine/createwebsocket
 */

// ---------------------------------------------------------------------------
// Configuration — REPLACE THESE BEFORE DEPLOYING
// ---------------------------------------------------------------------------

/** Base URL of the Alloya backend (no trailing slash). */
const ALLOYA_API_URL = 'https://alloya.ru/api';

/**
 * HMAC-SHA256 shared secret. Must match VOXIMPLANT_WEBHOOK_SECRET on the
 * backend. Use Voximplant's Application Properties to inject this so
 * the scenario file in source control stays free of credentials.
 */
const WEBHOOK_SECRET = '';

/** Audio encoding sent to the backend. ULAW matches our telephony path. */
const AUDIO_ENCODING = WebSocketAudioEncoding.ULAW;

/** Header name expected by the backend's VoximplantWebhookAdapter. */
const SIGNATURE_HEADER = 'X-Alloya-Signature';

// ---------------------------------------------------------------------------
// Globals
// ---------------------------------------------------------------------------

let ws = null;
let activeCall = null;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function endSession() {
    if (ws) {
        try { ws.close(); } catch (_) { /* ignore */ }
        ws = null;
    }
    VoxEngine.terminate();
}

/**
 * Compute hex-digest HMAC-SHA256 of ``body`` using ``secret``. The
 * VoxEngine global ``Crypto`` module exposes the same primitives that
 * Web Crypto / Node's ``crypto`` do; we use SHA-256 hex to match
 * ``hmac.compare_digest`` on the backend.
 */
function hmacSign(secret, body) {
    if (!secret) return '';
    return Crypto.createHmac('sha256', secret).update(body).digest('hex');
}

/**
 * Handle a control message received from the backend WebSocket.
 */
function handleServerMessage(msg) {
    let data;
    try {
        data = JSON.parse(msg);
    } catch (_) {
        Logger.write('Invalid JSON from server: ' + msg);
        return;
    }

    const event = data.event;

    if (event === 'clear') {
        if (activeCall) {
            activeCall.stopPlayback();
        }
    } else if (event === 'mark') {
        const markName = data.mark && data.mark.name;
        if (markName) {
            activeCall._pendingMark = markName;
        }
    }
    // 'media' events are forwarded automatically by ws.sendMediaTo(call).
}

function connectWebSocket(wsUrl, callId) {
    ws = VoxEngine.createWebSocket(wsUrl);

    ws.addEventListener(WebSocketEvents.OPEN, function () {
        Logger.write('WebSocket connected to ' + wsUrl);
        ws.send(JSON.stringify({
            event: 'start',
            stream_id: activeCall.id(),
            call_id: callId,
            caller: activeCall.callerid(),
            called: activeCall.number(),
            direction: activeCall.incoming() ? 'inbound' : 'outbound'
        }));

        activeCall.sendMediaTo(ws, {
            encoding: AUDIO_ENCODING,
            tag: 'caller-audio',
            customParameters: {}
        });
        ws.sendMediaTo(activeCall, { encoding: AUDIO_ENCODING });
    });

    ws.addEventListener(WebSocketEvents.MESSAGE, function (e) {
        handleServerMessage(e.text);
    });

    ws.addEventListener(WebSocketEvents.ERROR, function (e) {
        Logger.write('WebSocket error: ' + JSON.stringify(e));
        endSession();
    });

    ws.addEventListener(WebSocketEvents.CLOSE, function (e) {
        Logger.write('WebSocket closed: code=' + e.code + ' reason=' + e.reason);
        if (activeCall) {
            activeCall.hangup();
        }
    });
}

function attachCallListeners() {
    activeCall.addEventListener(CallEvents.ToneReceived, function (e) {
        if (ws && ws.readyState === WebSocketReadyState.OPEN) {
            ws.send(JSON.stringify({ event: 'dtmf', digit: e.tone }));
        }
    });

    activeCall.addEventListener(CallEvents.PlaybackFinished, function () {
        if (activeCall._pendingMark && ws && ws.readyState === WebSocketReadyState.OPEN) {
            ws.send(JSON.stringify({ event: 'mark', name: activeCall._pendingMark }));
            activeCall._pendingMark = null;
        }
    });

    activeCall.addEventListener(CallEvents.Disconnected, function () {
        Logger.write('Call disconnected');
        if (ws && ws.readyState === WebSocketReadyState.OPEN) {
            ws.send(JSON.stringify({ event: 'stop' }));
        }
        endSession();
    });

    activeCall.addEventListener(CallEvents.Failed, function (e) {
        Logger.write('Call failed: ' + e.code + ' ' + e.reason);
        endSession();
    });
}

// ---------------------------------------------------------------------------
// Inbound call handler
// ---------------------------------------------------------------------------

VoxEngine.addEventListener(AppEvents.CallAlerting, function (e) {
    activeCall = e.call;
    activeCall.answer();

    activeCall.addEventListener(CallEvents.Connected, function () {
        Logger.write('Inbound call connected: ' + activeCall.id());

        const registerUrl = ALLOYA_API_URL + '/webhook/call/scenario';
        const body = JSON.stringify({
            caller: activeCall.callerid(),
            called: activeCall.number(),
            session_id: activeCall.id()
        });
        const signature = hmacSign(WEBHOOK_SECRET, body);

        const headers = ['Content-Type: application/json'];
        if (signature) headers.push(SIGNATURE_HEADER + ': ' + signature);

        Net.httpRequestAsync(registerUrl, {
            method: 'POST',
            headers: headers,
            postData: body
        }).then(function (response) {
            // 200 → JSON {call_id, ws_url}
            // 401 → signature mismatch (config drift, not user-recoverable)
            // 422 → JSON problem-details (rejected for business reason)
            // 503 → JSON problem-details (capacity)
            let data;
            try {
                data = JSON.parse(response.text);
            } catch (err) {
                Logger.write('Failed to parse registration response (status=' + response.code + '): ' + response.text);
                endSession();
                return;
            }

            if (response.code !== 200) {
                Logger.write('Call rejected by backend (status=' + response.code + '): ' + (data.detail || data.title));
                activeCall.hangup();
                endSession();
                return;
            }

            Logger.write('Call registered: call_id=' + data.call_id + ' ws_url=' + data.ws_url);
            attachCallListeners();
            connectWebSocket(data.ws_url, data.call_id);

        }).catch(function (err) {
            Logger.write('HTTP registration failed: ' + err);
            endSession();
        });
    });
});

// ---------------------------------------------------------------------------
// Outbound call handler (started by StartScenarios API)
// ---------------------------------------------------------------------------

VoxEngine.addEventListener(AppEvents.Started, function () {
    var customData = VoxEngine.customData();
    if (!customData) return; // Not an outbound call.

    var params;
    try {
        params = JSON.parse(customData);
    } catch (_) {
        Logger.write('Invalid customData: ' + customData);
        VoxEngine.terminate();
        return;
    }

    if (!params.called_number || !params.ws_url) {
        Logger.write('Missing required outbound params');
        VoxEngine.terminate();
        return;
    }

    Logger.write('Outbound call to ' + params.called_number);

    activeCall = VoxEngine.callPSTN(params.called_number, params.outgoing_number || '');

    activeCall.addEventListener(CallEvents.Connected, function () {
        Logger.write('Outbound call connected: ' + activeCall.id());
        attachCallListeners();
        connectWebSocket(params.ws_url, params.call_id || activeCall.id());
    });

    activeCall.addEventListener(CallEvents.Failed, function (e) {
        Logger.write('Outbound call failed: ' + e.code + ' ' + e.reason);
        VoxEngine.terminate();
    });
});
