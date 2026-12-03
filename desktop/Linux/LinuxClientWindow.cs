using System;
using System.Collections.Concurrent;
using System.Globalization;
using System.Threading;
using System.Threading.Tasks;
using Photino.NET;

namespace DofusFarm.Engine
{
    public class LinuxClientWindow : IDisposable
    {
        private readonly ClientLaunchOptions _options;
        private readonly Action<string> _log;
        private readonly object _lifecycleGate = new object();
        private PhotinoWindow _window;
#if !LINUX
        private Thread _thread;
#endif
        private volatile bool _ready;
        private volatile bool _closed;
        private bool _nativeCreated;
        private bool _nativeCloseRequested;
        private int _closedNotified;
        private int _evalSeq;
        private readonly ConcurrentDictionary<int, TaskCompletionSource<string>> _pendingEvals = new ConcurrentDictionary<int, TaskCompletionSource<string>>();

        public string InstanceId { get { return _options.InstanceId; } }
        public bool IsReady { get { return _ready && !_closed; } }
        public event Action<string, string> OnAiRequest; // (instanceId, action)
        public event Action<string> OnReady;
        public event Action<string> OnFocused;
        public event Action<string> OnClosed;
        public event Action<string, string> OnLog; // (instanceId, msg)

        public LinuxClientWindow(ClientLaunchOptions options, Action<string> log)
        {
            _options = options;
            _log = log;
        }

        public void Start()
        {
#if LINUX
            PhotinoUiLoop.Post(ThreadMain, FailWindow);
#else
            _thread = new Thread(ThreadMain);
            _thread.IsBackground = true;
            _thread.Name = "Photino-" + (_options.InstanceId ?? "client");
            _thread.Start();
#endif
        }

        private void ThreadMain()
        {
            try
            {
                if (_closed) return;
                string title = string.IsNullOrEmpty(_options.DisplayName) ? (_options.InstanceId ?? "Dofus") : _options.DisplayName;
                _window = new PhotinoWindow()
                    .SetTitle(title)
                    .SetUseOsDefaultSize(false)
                    .SetSize(1280, 720)
                    .SetResizable(true)
                    .SetLogVerbosity(0);

                try { _window.SetDevToolsEnabled(true); } catch { }
                try { _window.Center(); } catch { }

                _window.RegisterWebMessageReceivedHandler(OnWebMessage);

                _window.RegisterWindowCreatedHandler((sender, args) =>
                {
                    _nativeCreated = true;
                    lock (_lifecycleGate)
                    {
                        if (_closed) { CloseNativeWindow(); return; }
                        _ready = true;
                        // Serialize readiness with close notifications so a close
                        // racing creation cannot leave the backend at Running.
                        try { OnReady?.Invoke(_options.InstanceId); }
                        catch (Exception ex) { Log("Ready handler error: " + ex.Message); }
                    }
                });
                _window.RegisterFocusInHandler((sender, args) =>
                {
                    try { OnFocused?.Invoke(_options.InstanceId); }
                    catch (Exception ex) { Log("Focus handler error: " + ex.Message); }
                });

                _window.RegisterWindowClosingHandler((sender, args) =>
                {
                    _nativeCloseRequested = true;
                    MarkClosed();
                    return false;
                });

                string url = BuildEntryUrl();
                Log("Loading " + url);
                _window.Load(url);

                // Maximize after load for proper canvas sizing on Linux.
                try { _window.SetMaximized(true); } catch { }

#if LINUX
                _window.CreateWindow();
#else
                _window.WaitForClose();
                MarkClosed();
#endif
            }
            catch (Exception ex)
            {
                FailWindow(ex);
            }
        }

        private void FailWindow(Exception error)
        {
            Log("Photino window error: " + error);
            MarkClosed();
        }

        private void MarkClosed()
        {
            lock (_lifecycleGate)
            {
                _closed = true;
                _ready = false;
                foreach (var item in _pendingEvals) item.Value.TrySetResult(null);
                _pendingEvals.Clear();
                NotifyClosed();
            }
        }

        /// <summary>Fire OnClosed at most once, from whichever path closed the window.</summary>
        private void NotifyClosed()
        {
            if (Interlocked.Exchange(ref _closedNotified, 1) != 0) return;
            try { OnClosed?.Invoke(_options.InstanceId); } catch { }
        }

        private string BuildEntryUrl()
        {
            string baseUrl = _options.EntryUrl;
            if (string.IsNullOrEmpty(baseUrl))
            {
                // Default: local web server
                int webPort = int.TryParse(Environment.GetEnvironmentVariable("DOFUS_WEB_PORT"), out var _wp) ? _wp : 8765;
                baseUrl = "http://127.0.0.1:" + webPort + "/standalone.html";
            }
            // Parse the query so fragments/duplicate keys cannot change the host
            // configuration. Relay port 0 is explicit: the server must not fall
            // back to some other instance's environment/default relay.
            var uri = new UriBuilder(baseUrl);
            var query = System.Web.HttpUtility.ParseQueryString(uri.Query);
            query["agent"] = "1";
            query["hostshim"] = "1";
            if (!string.IsNullOrEmpty(_options.InstanceId)) query["instance"] = _options.InstanceId;
            int relayPort = _options.ProxyPort >= 1 && _options.ProxyPort <= 65535 ? _options.ProxyPort : 0;
            query["relayPort"] = relayPort.ToString(CultureInfo.InvariantCulture);
            uri.Query = query.ToString();
            return uri.Uri.AbsoluteUri;
        }

        private void OnWebMessage(object sender, string message)
        {
            if (string.IsNullOrEmpty(message)) return;
            try
            {
                // Host eval result bridge
                if (message.Contains("\"__hostEvalResult\""))
                {
                    int id = ExtractInt(message, "__hostEvalResult");
                    if (id != 0 && _pendingEvals.TryRemove(id, out var tcs))
                    {
                        string result = ExtractJsonStringValue(message, "result");
                        if (result == null)
                        {
                            result = ExtractRawValue(message, "result");
                        }
                        if (result == null) result = "null";
                        tcs.TrySetResult(result);
                        return;
                    }
                }

                if (message.Contains("\"type\":\"AI_REQUEST\"") || message.Contains("\"type\": \"AI_REQUEST\""))
                {
                    string action = ExtractJsonStringValue(message, "action");
                    if (!string.IsNullOrEmpty(action))
                    {
                        Log("AI_REQUEST: " + action);
                        try { OnAiRequest?.Invoke(_options.InstanceId, action); } catch (Exception ex) { Log("AI handler error: " + ex.Message); }
                    }
                    return;
                }

                if (message.Contains("\"type\":\"open_oauth\"") || message.Contains("\"type\": \"open_oauth\""))
                {
                    string oauthUrl = ExtractJsonStringValue(message, "url");
                    if (!string.IsNullOrEmpty(oauthUrl))
                    {
                        oauthUrl = oauthUrl.Replace("\\/", "/");
                        Log("open_oauth: " + oauthUrl);
                        OpenOAuthWindow(oauthUrl);
                    }
                    return;
                }

                if (message.Contains("\"type\":\"CONSOLE_LOG\"")) return; // noisy

                // Forward other messages as log for visibility
                if (message.Length < 500 && (message.Contains("\"type\"")))
                {
                    Log("msg: " + message);
                }
            }
            catch (Exception ex)
            {
                Log("WebMessage error: " + ex.Message);
            }
        }

        private void OpenOAuthWindow(string oauthUrl)
        {
            var t = new Thread(() =>
            {
                try
                {
                    const string cbFile = "/tmp/dofustouch_oauth_callback.txt";
                    try { if (System.IO.File.Exists(cbFile)) System.IO.File.Delete(cbFile); } catch { }

                    string chrome = System.IO.File.Exists("/usr/bin/chromium") ? "/usr/bin/chromium"
                                  : System.IO.File.Exists("/usr/bin/google-chrome") ? "/usr/bin/google-chrome"
                                  : "xdg-open";
                    var psi = new System.Diagnostics.ProcessStartInfo
                    {
                        FileName = chrome,
                        UseShellExecute = false
                    };
                    if (chrome != "xdg-open")
                    {
                        psi.ArgumentList.Add("--user-data-dir=/tmp/dofus-oauth-profile");
                        psi.ArgumentList.Add("--window-size=520,720");
                        psi.ArgumentList.Add("--app=" + oauthUrl);
                    }
                    else
                    {
                        psi.ArgumentList.Add(oauthUrl);
                    }
                    System.Diagnostics.Process.Start(psi);

                    for (int i = 0; i < 240; i++)
                    {
                        Thread.Sleep(500);
                        if (System.IO.File.Exists(cbFile))
                        {
                            string cbUrl = System.IO.File.ReadAllText(cbFile).Trim();
                            try { System.IO.File.Delete(cbFile); } catch { }
                            var uri = new Uri(cbUrl);
                            var query = System.Web.HttpUtility.ParseQueryString(uri.Query);
                            string code = query["code"];
                            if (!string.IsNullOrEmpty(code))
                            {
                                Log("oauth code received: " + (code.Length > 8 ? code.Substring(0, 8) + "..." : code));
                                string escapedUrl = cbUrl.Replace("\\", "\\\\").Replace("'", "\\'");
                                _ = ExecuteScriptAsync(
                                    "window.IonicDeeplink && window.IonicDeeplink.fire({ url: '" + escapedUrl + "' });",
                                    3000);
                            }
                            return;
                        }
                    }
                }
                catch (Exception ex)
                {
                    Log("OpenOAuthWindow error: " + ex.Message);
                }
            });
            t.IsBackground = true;
            t.Start();
        }

        public virtual Task<string> ExecuteScriptAsync(string script, int timeoutMs)
        {
            if (_window == null || !IsReady) return Task.FromResult<string>(null);
            int id = Interlocked.Increment(ref _evalSeq);
            var tcs = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
            _pendingEvals[id] = tcs;

            RunOnWindowThread(() =>
            {
                if (_closed)
                {
                    if (_pendingEvals.TryRemove(id, out var pending)) pending.TrySetResult(null);
                    return;
                }
                string payload = "{\"__hostEval\":" + id + ",\"script\":" + JsonQuote(script) + "}";
                _window.SendWebMessage(payload);
            }, ex =>
            {
                _pendingEvals.TryRemove(id, out _);
                tcs.TrySetResult("{\"ok\":false,\"error\":" + JsonQuote(ex.Message) + "}");
            });

            var delay = Task.Delay(timeoutMs).ContinueWith(_ =>
            {
                if (_pendingEvals.TryRemove(id, out var pending))
                    pending.TrySetResult(null);
            });
            return tcs.Task;
        }

        public void SendState(string script)
        {
            _ = ExecuteScriptAsync(script, 2000);
        }

        public void Close()
        {
            if (_closed) return;
            var window = _window;
            MarkClosed();
            if (window != null) RunOnWindowThread(CloseNativeWindow, ex => Log("Close failed: " + ex.Message));
        }

        // Runs only on the native owner thread. A close requested during startup
        // is also handled by WindowCreated, without closing the same handle twice.
        private void CloseNativeWindow()
        {
            if (!_nativeCreated || _nativeCloseRequested) return;
            _nativeCloseRequested = true;
            _window.Close();
        }

        public virtual void Focus()
        {
            var window = _window;
            if (window == null || !IsReady) return;
            RunOnWindowThread(() =>
            {
                if (_closed || !_ready) return;
#if LINUX
                window.Restore();
#else
                throw new PlatformNotSupportedException("Linux window activation requires the Linux host.");
#endif
            }, ex => Log("Window activation failed: " + ex.Message));
        }

        public void SetMaximized(bool maximized)
        {
            if (_window == null || _closed) return;
            RunOnWindowThread(() => { if (!_closed) _window.SetMaximized(maximized); },
                ex => Log("Maximize failed: " + ex.Message));
        }

        private void RunOnWindowThread(Action action, Action<Exception> failed)
        {
#if LINUX
            PhotinoUiLoop.Post(action, failed);
#else
            try { _window.Invoke(action); }
            catch (Exception ex) { failed(ex); }
#endif
        }

        private void Log(string msg)
        {
            string line = "[" + (_options.InstanceId ?? "?") + "] " + msg;
            try { _log?.Invoke(line); } catch { }
            try { OnLog?.Invoke(_options.InstanceId, line); } catch { }
        }

        private static string JsonQuote(string s)
        {
            if (s == null) return "null";
            var sb = new System.Text.StringBuilder(s.Length + 2);
            sb.Append('"');
            foreach (char c in s)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) sb.AppendFormat("\\u{0:x4}", (int)c);
                        else sb.Append(c);
                        break;
                }
            }
            sb.Append('"');
            return sb.ToString();
        }

        private static int ExtractInt(string json, string key)
        {
            string pat = "\"" + key + "\":";
            int i = json.IndexOf(pat, StringComparison.Ordinal);
            if (i < 0) return 0;
            i += pat.Length;
            while (i < json.Length && (json[i] == ' ' || json[i] == '\t')) i++;
            int start = i;
            while (i < json.Length && (char.IsDigit(json[i]) || json[i] == '-')) i++;
            if (i == start) return 0;
            int.TryParse(json.Substring(start, i - start), out int val);
            return val;
        }

        private static string ExtractJsonStringValue(string json, string key)
        {
            string pat = "\"" + key + "\"";
            int i = json.IndexOf(pat, StringComparison.Ordinal);
            if (i < 0) return null;
            i = json.IndexOf(':', i + pat.Length);
            if (i < 0) return null;
            i++;
            while (i < json.Length && char.IsWhiteSpace(json[i])) i++;
            if (i >= json.Length || json[i] != '"') return null;
            i++;
            var sb = new System.Text.StringBuilder();
            while (i < json.Length)
            {
                char c = json[i++];
                if (c == '"') break;
                if (c == '\\' && i < json.Length)
                {
                    char e = json[i++];
                    switch (e)
                    {
                        case '"': sb.Append('"'); break;
                        case '\\': sb.Append('\\'); break;
                        case 'n': sb.Append('\n'); break;
                        case 'r': sb.Append('\r'); break;
                        case 't': sb.Append('\t'); break;
                        case 'u':
                            if (i + 4 <= json.Length && int.TryParse(json.Substring(i, 4), System.Globalization.NumberStyles.HexNumber, null, out int cp))
                            { sb.Append((char)cp); i += 4; }
                            break;
                        default: sb.Append(e); break;
                    }
                }
                else sb.Append(c);
            }
            return sb.ToString();
        }

        private static string ExtractRawValue(string json, string key)
        {
            string pat = "\"" + key + "\":";
            int i = json.IndexOf(pat, StringComparison.Ordinal);
            if (i < 0) return null;
            i += pat.Length;
            while (i < json.Length && char.IsWhiteSpace(json[i])) i++;
            if (i >= json.Length) return null;
            if (json[i] == '"') return ExtractJsonStringValue(json, key);
            // raw literal (number, bool, null, object/array) - crude but sufficient
            int start = i; int depth = 0; bool inStr = false;
            while (i < json.Length)
            {
                char c = json[i];
                if (inStr) { if (c == '\\') i++; else if (c == '"') inStr = false; i++; continue; }
                if (c == '"') { inStr = true; i++; continue; }
                if (c == '{' || c == '[') depth++;
                if (c == '}' || c == ']') { depth--; if (depth < 0) break; i++; if (depth == 0) break; continue; }
                if (depth == 0 && (c == ',' || c == '}')) break;
                i++;
            }
            return json.Substring(start, i - start).Trim();
        }

        public void Dispose()
        {
            Close();
        }
    }
}
