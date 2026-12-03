using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using DofusFarm.Engine;
using DofusFarm.UI;
using Majorsilence.Forms.Headless;
using FormsPlatform = Majorsilence.Forms.Backends.Platform;

internal static class Program
{
    private static int Main(string[] args)
    {
        try
        {
            if (args.Contains("--native")) NativeWindowsWithLauncherLoop();
            else
            {
                UnsupportedLaunchFailsBeforeStartup();
                EntryUrlUsesActualRelay();
                HostCallbacksReachRequestedWindows();
                UiWorkRunsOnOwnerThread();
            }
            Console.WriteLine("PASS Linux host checks" + (args.Contains("--native") ? " (native GTK/WebKit)" : ""));
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex);
            return 1;
        }
    }

    private static void Check(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }

    private static void UnsupportedLaunchFailsBeforeStartup()
    {
        TextWriter previousOutput = Console.Out;
        TextWriter previousError = Console.Error;
        try
        {
            foreach (string[] arguments in new[] {
                new[] { "--headless", "--launch", "dofus-01" },
                new[] { "--launch", "dofus-02", "--no-window" },
                new[] { "--launch" },
                new[] { "--launch", "--headless" }
            })
            {
                using var output = new StringWriter();
                using var error = new StringWriter();
                Console.SetOut(output);
                Console.SetError(error);
                int result = DofusFarm.LinuxProgram.Main(arguments);
                Check(result == 2, "unsupported launch must report a command-line error");
                Check(output.ToString().Length == 0, "invalid launch started the host before validating its arguments");
                Check(error.ToString().Contains("--launch"), "invalid launch must explain how to correct the request");
            }
        }
        finally
        {
            Console.SetOut(previousOutput);
            Console.SetError(previousError);
        }
        Console.WriteLine("PASS unsupported headless launch and missing instance rejected before host startup");
    }

    private static void Until(Func<bool> condition, string message, Action? pump = null, int milliseconds = 5000)
    {
        var clock = Stopwatch.StartNew();
        while (!condition() && clock.ElapsedMilliseconds < milliseconds)
        {
            pump?.Invoke();
            Thread.Sleep(10);
        }
        Check(condition(), message);
    }

    private static void EntryUrlUsesActualRelay()
    {
        var options = new ClientLaunchOptions
        {
            InstanceId = "slot & two",
            EntryUrl = "http://127.0.0.1:8765/standalone.html?relayPort=1&instance=stale&custom=yes#screen",
            ProxyPort = 8893
        };
        var window = new LinuxClientWindow(options, Console.WriteLine);
        var method = typeof(LinuxClientWindow).GetMethod("BuildEntryUrl", BindingFlags.Instance | BindingFlags.NonPublic)!;
        Uri Build() => new((string)method.Invoke(window, null)!);
        var uri = Build();
        var query = System.Web.HttpUtility.ParseQueryString(uri.Query);
        Check(query["relayPort"] == "8893", "launch options must override stale relay query");
        Check(query["instance"] == options.InstanceId, "instance query must round-trip special characters");
        Check(query["agent"] == "1" && query["hostshim"] == "1", "host bridge must be enabled");
        Check(query["custom"] == "yes" && uri.Fragment == "#screen", "unrelated query/fragment must survive");
        foreach (int invalid in new[] { -1, 0, 65536 })
        {
            options.ProxyPort = invalid;
            Check(System.Web.HttpUtility.ParseQueryString(Build().Query)["relayPort"] == "0",
                "invalid/absent relay must explicitly disable unrelated environment fallback");
        }
        Console.WriteLine("PASS per-instance launch URL and disabled-relay contract");
    }

    private sealed class FakeWindow : LinuxClientWindow
    {
        public readonly ConcurrentQueue<string> Scripts = new();
        public int FocusRequests;
        public string Result = "true";
        public FakeWindow(string id) : base(new ClientLaunchOptions { InstanceId = id }, null) { }
        public override void Focus() => Interlocked.Increment(ref FocusRequests);
        public override Task<string> ExecuteScriptAsync(string script, int timeoutMs)
        {
            Scripts.Enqueue(script);
            return Task.FromResult(Result);
        }
    }

    private static void HostCallbacksReachRequestedWindows()
    {
        var logs = new ConcurrentQueue<string>();
        var backend = new LinuxWebViewBackend(Path.GetTempPath(), logs.Enqueue);
        // Inject window doubles at the backend boundary; no native handle or
        // private Photino state is accessed. The production routing methods run.
        var field = typeof(LinuxWebViewBackend).GetField("_windows", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var windows = (ConcurrentDictionary<string, LinuxClientWindow>)field.GetValue(backend)!;
        var first = new FakeWindow("first");
        var second = new FakeWindow("second");
        windows[first.InstanceId] = first;
        windows[second.InstanceId] = second;
        backend.Focus("SECOND");
        backend.Focus("missing");
        Check(second.FocusRequests == 1 && first.FocusRequests == 0, "focus must target the requested instance");
        backend.ExecuteScriptOnInstance("second", "window.targeted = 1");
        Until(() => second.Scripts.Count == 1, "targeted script was not delivered");
        Check(first.Scripts.IsEmpty, "targeted script must not reach another instance");
        backend.ExecuteScriptOnAllInstances("window.broadcast = 1");
        Until(() => first.Scripts.Count == 1 && second.Scripts.Count == 2, "broadcast must reach both instances");
        second.Result = "{\"__err\":\"fixture script error\"}";
        backend.ExecuteScriptOnInstance("second", "throw new Error('fixture script error')");
        Until(() => logs.Any(line => line.Contains("fixture script error")), "host script errors must be reported");
        windows.Clear(); // No native windows or autopilot stop files belong to this routing test.
        backend.Dispose();
        Console.WriteLine("PASS targeted focus and host-script delivery");
    }

    private sealed class BackendContext : SynchronizationContext
    {
        public override void Post(SendOrPostCallback callback, object? state) => FormsPlatform.Backend.Post(() => callback(state));
        public override void Send(SendOrPostCallback callback, object? state) => FormsPlatform.Backend.Invoke(() => callback(state));
    }

    private static void UiWorkRunsOnOwnerThread()
    {
        FormsPlatform.Backend = new HeadlessPlatformBackend();
        FormsPlatform.Backend.Initialize();
        SynchronizationContext? previous = SynchronizationContext.Current;
        bool refusedEarlyCapture = false;
        try { UiThread.Capture(); }
        catch (InvalidOperationException) { refusedEarlyCapture = true; }
        Check(refusedEarlyCapture, "capture must reject a missing GUI synchronization context");
        int earlyThread = 0;
        Task.Run(() => UiThread.Post(() => earlyThread = Environment.CurrentManagedThreadId)).GetAwaiter().GetResult();
        Check(earlyThread == 0, "an early background producer must not run UI work or own the dispatcher");
        SynchronizationContext.SetSynchronizationContext(new BackendContext());
        int owner = Environment.CurrentManagedThreadId;
        UiThread.Capture();
        try
        {
            Until(() => earlyThread != 0, "early UI work was not delivered after initialization", FormsPlatform.Backend.DoEvents);
            Check(earlyThread == owner, "early UI work did not move onto the initialized owner thread");
            int postedThread = 0;
            Task.Run(() => UiThread.SafeBeginInvoke(() => postedThread = Environment.CurrentManagedThreadId)).GetAwaiter().GetResult();
            Until(() => postedThread != 0, "UI timer did not drain posted work", FormsPlatform.Backend.DoEvents);
            Check(postedThread == owner, "background UI post ran on a worker instead of the owner");

            int forcedDrainThread = 0;
            UiDispatcher.Instance.Post(() => forcedDrainThread = Environment.CurrentManagedThreadId);
            Task.Run(() => UiDispatcher.Instance.Drain()).GetAwaiter().GetResult();
            Check(forcedDrainThread == 0, "a worker Drain call must not execute GUI actions inline");
            Until(() => forcedDrainThread != 0, "worker Drain was not marshalled", FormsPlatform.Backend.DoEvents);
            Check(forcedDrainThread == owner, "marshalled Drain used the wrong thread");

            int sentThread = 0;
            Task sender = Task.Run(() => UiThread.Send(() => sentThread = Environment.CurrentManagedThreadId));
            Until(() => sender.IsCompleted, "synchronous UI send did not complete", FormsPlatform.Backend.DoEvents);
            sender.GetAwaiter().GetResult();
            Check(sentThread == owner, "synchronous UI send used the wrong thread");
            Console.WriteLine("PASS UI timer, worker drain and synchronous send thread ownership");
        }
        finally
        {
            UiDispatcher.Instance.Stop();
            SynchronizationContext.SetSynchronizationContext(previous);
        }
    }

    private static void NativeWindowsWithLauncherLoop()
    {
        // Use the actual Avalonia backend as well as GTK. This exercises their
        // coexistence and the production GUI timer without constructing the
        // game launcher or starting any of its account/AI/network services.
        FormsPlatform.Backend.Initialize();
        UiThread.Capture();
        int owner = Environment.CurrentManagedThreadId;
        using var launcher = new Majorsilence.Forms.Form
        {
            Text = "Linux host dispatcher smoke",
            Width = 360,
            Height = 160
        };
        Task worker = Task.Run(() =>
        {
            try
            {
                int delivered = 0;
                UiThread.Send(() => delivered = Environment.CurrentManagedThreadId);
                Check(delivered == owner, "the actual Avalonia timer did not deliver work on the launcher thread");
                NativeWindows();
            }
            finally { FormsPlatform.Backend.Post(() => launcher.Close()); }
        });
        try
        {
            Majorsilence.Forms.Application.Run(launcher);
            worker.GetAwaiter().GetResult();
        }
        finally { UiDispatcher.Instance.Stop(); }
    }

    private static void NativeWindows()
    {
        using var server = new LocalPage();
        var windows = new List<LinuxClientWindow>();
        var createdThreads = new ConcurrentDictionary<string, int>();
        string? focused = null;
        LinuxClientWindow NewWindow(string id)
        {
            var window = new LinuxClientWindow(new ClientLaunchOptions
            {
                InstanceId = id,
                DisplayName = "Dofus host smoke " + id,
                EntryUrl = server.Url,
                ProxyPort = 0
            }, Console.WriteLine);
            window.OnReady += key => createdThreads[key] = Environment.CurrentManagedThreadId;
            window.OnFocused += key => Volatile.Write(ref focused, key);
            windows.Add(window);
            window.Start();
            Until(() => window.IsReady, id + " was not created", milliseconds: 15000);
            Evaluate(window, "21 * 2", "42");
            return window;
        }

        try
        {
            var first = NewWindow("first");
            var second = NewWindow("second");
            Check(first.IsReady && second.IsReady, "creating the second window must not close either client");
            Check(createdThreads["first"] == createdThreads["second"] && createdThreads["first"] != Environment.CurrentManagedThreadId,
                "both native windows must be created on one separate GTK owner thread");

            second.Focus();
            Until(() => Volatile.Read(ref focused) == "second", "second window did not receive initial native focus");
            first.Focus();
            Until(() => Volatile.Read(ref focused) == "first", "first window did not receive native focus");
            second.Focus();
            Until(() => Volatile.Read(ref focused) == "second", "second window did not receive native focus");
            NativePointerGesture(second);

            first.Close();
            Check(!first.IsReady, "closed first window still reports ready");
            Evaluate(second, "6 * 7", "42");
            Check(second.IsReady, "closing the first root window stopped the second");

            using var pendingReachedPage = new ManualResetEventSlim();
            second.OnLog += (_, line) => { if (line.Contains("test_pending")) pendingReachedPage.Set(); };
            Task<string> pending = second.ExecuteScriptAsync("window.__skipNextReply = true; 123", 10000);
            Check(pendingReachedPage.Wait(5000), "pending evaluation did not reach the local page");
            second.Close();
            Check(pending.Wait(2000), "close must complete pending host evaluations");
            Check(pending.Result == null, "closed-window evaluation must report no result");

            var reopened = NewWindow("reopened");
            Evaluate(reopened, "40 + 2", "42");
            reopened.Close();
            Check(PhotinoUiLoop.Shutdown(), "GTK loop did not shut down within its deadline");
            Console.WriteLine("PASS native two-window focus, close-first continuity, pending-eval cleanup and reopen");
        }
        finally
        {
            foreach (var window in windows) window.Close();
            PhotinoUiLoop.Shutdown();
        }
    }

    private static void Evaluate(LinuxClientWindow window, string script, string expected)
    {
        var clock = Stopwatch.StartNew();
        string? result = null;
        while (clock.ElapsedMilliseconds < 15000)
        {
            result = window.ExecuteScriptAsync(script, 1000).GetAwaiter().GetResult();
            if (result == expected) return;
            Thread.Sleep(25);
        }
        throw new InvalidOperationException(window.InstanceId + " did not evaluate local HTML: " + (result ?? "no reply"));
    }

    private static void NativePointerGesture(LinuxClientWindow window)
    {
        // XTest input travels through X11, GTK and WebKit before reaching the
        // shipped adapter and the real client bundle's input module. No DOM
        // dispatchEvent call stands in for the native mouse stream here.
        var info = new ProcessStartInfo("xdotool") { UseShellExecute = false };
        foreach (string argument in new[] {
            "getactivewindow", "mousemove", "--sync", "--window", "%1", "320", "240",
            // Window 0 forces XTest instead of xdotool's stack-targeted XSendEvent.
            "mousedown", "--window", "0", "1", "sleep", "0.05",
            "mousemove", "--sync", "--window", "%1", "400", "300", "sleep", "0.05", "mouseup", "--window", "0", "1"
        }) info.ArgumentList.Add(argument);
        using var input = Process.Start(info) ?? throw new InvalidOperationException("xdotool did not start");
        if (!input.WaitForExit(5000))
        {
            input.Kill(entireProcessTree: true);
            throw new InvalidOperationException("Native pointer injection exceeded its deadline");
        }
        Check(input.ExitCode == 0, "Native pointer injection failed");
        Evaluate(window,
            "window.__gesture.start === 1 && window.__gesture.end === 1 && window.__gesture.move >= 1" +
            " && window.__gesture.cancel === 0 && window.__gesture.nativeStart === 1 && window.__gesture.nativeEnd === 1" +
            " && window.__gesture.error === null && window.__gesture.maxTouchCount === 1" +
            " && window.__gesture.endX > window.__gesture.startX && window.__gesture.endY > window.__gesture.startY",
            "true");
        string details = window.ExecuteScriptAsync("window.__gesture", 1000).GetAwaiter().GetResult();
        Console.WriteLine("PASS native pointer drag through shipped client input: " + details);
    }

    private sealed class LocalPage : IDisposable
    {
        private readonly HttpListener _listener = new();
        private readonly Task _serve;
        private readonly string _inputAdapter;
        private readonly string _vendorInput;
        public string Url { get; }

        public LocalPage()
        {
            string root = RepositoryRoot();
            _inputAdapter = File.ReadAllText(Path.Combine(root, "client", "www", "js", "linux-input.js"));
            string bundle = File.ReadAllText(Path.Combine(root, "client", "www", "build", "script.js"));
            int moduleStart = bundle.IndexOf("function(e,t){var i=!1;\"ontouchstart\"in window", StringComparison.Ordinal);
            int moduleEnd = moduleStart < 0 ? -1 : bundle.IndexOf("},function(e,t){", moduleStart, StringComparison.Ordinal);
            Check(moduleStart >= 0 && moduleEnd > moduleStart, "the shipped vendor input module must be identifiable");
            _vendorInput = "var inputModule={exports:{}};(" + bundle.Substring(moduleStart, moduleEnd + 1 - moduleStart)
                + ")(inputModule,{});window.__vendorInput=inputModule.exports;";
            using var portFinder = new TcpListener(IPAddress.Loopback, 0);
            portFinder.Start();
            int port = ((IPEndPoint)portFinder.LocalEndpoint).Port;
            portFinder.Stop();
            string origin = "http://127.0.0.1:" + port + "/";
            Url = origin + "host-smoke.html";
            _listener.Prefixes.Add(origin);
            _listener.Start();
            _serve = Task.Run(async () =>
            {
                while (_listener.IsListening)
                {
                    HttpListenerContext context;
                    try { context = await _listener.GetContextAsync(); }
                    catch (Exception) when (!_listener.IsListening) { break; }
                    context.Response.Headers["Content-Security-Policy"] = "default-src 'none'; script-src 'self' 'unsafe-inline' 'unsafe-eval'";
                    string path = context.Request.Url!.AbsolutePath;
                    bool script = path == "/linux-input.js" || path == "/vendor-input.js";
                    context.Response.ContentType = script ? "text/javascript; charset=utf-8" : "text/html; charset=utf-8";
                    byte[] body = Encoding.UTF8.GetBytes(path == "/linux-input.js" ? _inputAdapter : path == "/vendor-input.js" ? _vendorInput : Html);
                    await context.Response.OutputStream.WriteAsync(body);
                    context.Response.Close();
                }
            });
        }

        private const string Html = """
            <!doctype html><title>Local host smoke</title><p>No game or external assets</p>
            <script>window.__DOFUS_INPUT_MODE = 'native';</script>
            <script src="/linux-input.js"></script><script src="/vendor-input.js"></script>
            <script>
            window.__gesture = { mode: window.__vendorInput.events.start, start: 0, move: 0, end: 0, cancel: 0,
              nativeStart: 0, nativeEnd: 0, maxTouchCount: 0, error: null };
            ['start', 'move', 'end', 'cancel'].forEach(function(kind) {
              var eventName = window.__vendorInput.events[kind];
              if (!eventName) return;
              document.addEventListener(eventName, function(event) {
                if (kind === 'move' && (!window.__gesture.start || window.__gesture.end)) return;
                window.__gesture[kind]++;
                try {
                  var position = window.__vendorInput.getPosition(event);
                  window.__gesture.maxTouchCount = Math.max(window.__gesture.maxTouchCount, position.touchCount);
                  window.__gesture[kind + 'X'] = position.x;
                  window.__gesture[kind + 'Y'] = position.y;
                } catch (error) { window.__gesture.error = String(error); }
              });
            });
            document.addEventListener('touchcancel', function() { window.__gesture.cancel++; });
            var pointer = typeof window.PointerEvent === 'function';
            document.addEventListener(pointer ? 'pointerdown' : 'mousedown', function(event) {
              if (event.isTrusted) window.__gesture.nativeStart++;
            });
            document.addEventListener(pointer ? 'pointerup' : 'mouseup', function(event) {
              if (event.isTrusted) window.__gesture.nativeEnd++;
            });
            window.external.receiveMessage(function(message) {
              var request = typeof message === 'string' ? JSON.parse(message) : message;
              if (!request.__hostEval) return;
              var result;
              try { result = eval(request.script); } catch (error) { result = {__err: String(error)}; }
              if (window.__skipNextReply) {
                window.__skipNextReply = false;
                window.external.sendMessage(JSON.stringify({type: 'test_pending'}));
                return;
              }
              var encoded = JSON.stringify(result);
              window.external.sendMessage(JSON.stringify({__hostEvalResult: request.__hostEval, result: encoded === undefined ? 'null' : encoded}));
            });
            </script>
            """;

        private static string RepositoryRoot()
        {
            foreach (string start in new[] { Directory.GetCurrentDirectory(), AppContext.BaseDirectory })
                for (var current = new DirectoryInfo(start); current != null; current = current.Parent)
                    if (File.Exists(Path.Combine(current.FullName, "client", "www", "js", "linux-input.js"))) return current.FullName;
            throw new InvalidOperationException("Run the host smoke test from the source checkout");
        }

        public void Dispose()
        {
            _listener.Stop();
            _listener.Close();
            Check(_serve.Wait(2000), "local test server did not stop");
            _serve.GetAwaiter().GetResult();
        }
    }
}
