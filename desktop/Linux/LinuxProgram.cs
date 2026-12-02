#if LINUX
using System;
using System.Diagnostics;
using System.IO;
using System.Threading;
using DofusFarm.Engine;
using DofusFarm.UI;

namespace DofusFarm
{
    public static class LinuxProgram
    {
        private static Process _webServer;
        private static AgentDirectiveBridge _bridge;
        private static LinuxWebViewBackend _backend;

        public static int Main(string[] args)
        {
            try
            {
                string repoRoot = FindRepoRoot();
                Console.WriteLine("[DofusFarm.Linux] repo: " + repoRoot);

                UiThread.Capture();

                // Goal 3: sync client build at startup
                RunSyncClientBuild(repoRoot);

                // Start web server
                StartWebServer(repoRoot);

                // Start backend
                _backend = new LinuxWebViewBackend(repoRoot, msg => Console.WriteLine(msg));
                _backend.OnStateChanged += (id, st) => Console.WriteLine("[STATE] " + id + " -> " + st);

                // Start agent bridge
                _bridge = new AgentDirectiveBridge(_backend, SlotToInstance, msg => Console.WriteLine(msg));
                _bridge.Start();
                Console.WriteLine("[DofusFarm.Linux] bridge: http://127.0.0.1:" + _bridge.Port + "/agent/health");

                bool headless = HasFlag(args, "--headless") || HasFlag(args, "--no-window");

                if (!headless)
                {
                    string instanceId = GetArg(args, "--launch") ?? "dofus-01";
                    LaunchInstance(instanceId, repoRoot);
                }
                else
                {
                    Console.WriteLine("[DofusFarm.Linux] Headless mode: bridge+web server only (no GUI window)");
                }

                Console.WriteLine("[DofusFarm.Linux] Running. Ctrl+C to stop.");
                Console.CancelKeyPress += (_, e) => { e.Cancel = true; Shutdown(); Environment.Exit(0); };
                while (true) Thread.Sleep(1000);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("[FATAL] " + ex);
                return 1;
            }
            finally
            {
                Shutdown();
            }
        }

        private static void LaunchInstance(string instanceId, string repoRoot)
        {
            int webPort = GetIntEnv("DOFUS_WEB_PORT", 8765);
            var opts = new ClientLaunchOptions
            {
                InstanceId = instanceId,
                DisplayName = instanceId,
                EntryUrl = "http://127.0.0.1:" + webPort + "/standalone.html?agent=1&hostshim=1&instance=" + Uri.EscapeDataString(instanceId),
            };
            _backend.Start(opts);
        }

        private static string SlotToInstance(int slot)
        {
            if (slot <= 0) return "dofus-01";
            return "dofus-" + slot.ToString("D2");
        }

        private static void StartWebServer(string repoRoot)
        {
            int webPort = GetIntEnv("DOFUS_WEB_PORT", 8765);
            string serverJs = Path.Combine(repoRoot, "tools", "linux-web-server.js");
            if (!File.Exists(serverJs))
            {
                Console.WriteLine("[WARN] linux-web-server.js not found at " + serverJs);
                return;
            }
            // Check if already running
            try
            {
                using (var c = new System.Net.Sockets.TcpClient())
                {
                    c.Connect("127.0.0.1", webPort);
                    Console.WriteLine("[DofusFarm.Linux] web server already on :" + webPort);
                    return;
                }
            }
            catch { }

            var psi = new ProcessStartInfo();
            psi.FileName = "node";
            psi.Arguments = "\"" + serverJs + "\"";
            psi.WorkingDirectory = repoRoot;
            psi.UseShellExecute = false;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.CreateNoWindow = true;
            psi.Environment["DOFUS_WEB_PORT"] = webPort.ToString();
            _webServer = Process.Start(psi);
            if (_webServer != null)
            {
                _webServer.OutputDataReceived += (_, e) => { if (e.Data != null) Console.WriteLine("[web] " + e.Data); };
                _webServer.ErrorDataReceived += (_, e) => { if (e.Data != null) Console.WriteLine("[web:err] " + e.Data); };
                try { _webServer.BeginOutputReadLine(); } catch { }
                try { _webServer.BeginErrorReadLine(); } catch { }
                Console.WriteLine("[DofusFarm.Linux] web server starting on :" + webPort);
                // Give it a moment
                Thread.Sleep(1000);
            }
        }

        private static void RunSyncClientBuild(string repoRoot)
        {
            try
            {
                string script = Path.Combine(repoRoot, "tools", "sync_client_build.py");
                if (!File.Exists(script)) { Console.WriteLine("[SYNC] sync_client_build.py not found, skipping"); return; }
                string python = ResolvePython(repoRoot);
                var psi = new ProcessStartInfo();
                psi.FileName = python;
                psi.Arguments = "\"" + script + "\" --check-only";
                psi.WorkingDirectory = repoRoot;
                psi.UseShellExecute = false;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.CreateNoWindow = true;
                var p = Process.Start(psi);
                if (p == null) return;
                string stdout = p.StandardOutput.ReadToEnd();
                string stderr = p.StandardError.ReadToEnd();
                p.WaitForExit(120000);
                if (!string.IsNullOrWhiteSpace(stdout)) Console.WriteLine("[SYNC] " + stdout.Trim());
                if (!string.IsNullOrWhiteSpace(stderr)) Console.WriteLine("[SYNC:err] " + stderr.Trim());
                if (p.ExitCode == 2)
                {
                    Console.WriteLine("[SYNC] Drift detected; running sync...");
                    var psi2 = new ProcessStartInfo(python, "\"" + script + "\"")
                    {
                        WorkingDirectory = repoRoot,
                        UseShellExecute = false,
                        RedirectStandardOutput = true,
                        RedirectStandardError = true,
                        CreateNoWindow = true
                    };
                    var p2 = Process.Start(psi2);
                    if (p2 != null)
                    {
                        Console.WriteLine("[SYNC] " + p2.StandardOutput.ReadToEnd().Trim());
                        string e2 = p2.StandardError.ReadToEnd().Trim();
                        if (!string.IsNullOrWhiteSpace(e2)) Console.WriteLine("[SYNC:err] " + e2);
                        p2.WaitForExit(300000);
                        Console.WriteLine("[SYNC] exit " + p2.ExitCode);
                    }
                }
            }
            catch (Exception ex)
            {
                Console.WriteLine("[SYNC] failed: " + ex.Message);
            }
        }

        private static string ResolvePython(string repoRoot)
        {
            bool isWindows = Environment.OSVersion.Platform == PlatformID.Win32NT;
            string[] candidates = isWindows
                ? new[]
                {
                    Path.Combine(repoRoot, "runtimes", "python", "python.exe"),
                    "python3",
                    "python",
                }
                : new[]
                {
                    Path.Combine(repoRoot, "runtimes", "python", "bin", "python3"),
                    Path.Combine(repoRoot, "runtimes", "python", "bin", "python"),
                    "/usr/bin/python3",
                    "/usr/bin/python",
                    "python3",
                    "python",
                };
            foreach (var c in candidates)
            {
                if (Path.IsPathRooted(c) && File.Exists(c)) return c;
                // bare command - let Process.Start resolve it
                if (!Path.IsPathRooted(c)) return c;
            }
            return isWindows ? "python" : "python3";
        }

        private static string FindRepoRoot()
        {
            string dir = AppContext.BaseDirectory;
            for (int i = 0; i < 8; i++)
            {
                if (File.Exists(Path.Combine(dir, "tools", "sync_client_build.py"))) return dir;
                var parent = Directory.GetParent(dir);
                if (parent == null) break;
                dir = parent.FullName;
            }
            return Directory.GetCurrentDirectory();
        }

        private static void Shutdown()
        {
            try { _bridge?.Dispose(); } catch { }
            try { _backend?.Dispose(); } catch { }
            try { if (_webServer != null && !_webServer.HasExited) _webServer.Kill(); } catch { }
        }

        private static string GetArg(string[] args, string name)
        {
            for (int i = 0; i < args.Length - 1; i++)
                if (string.Equals(args[i], name, StringComparison.OrdinalIgnoreCase)) return args[i + 1];
            return null;
        }

        private static bool HasFlag(string[] args, string name)
        {
            for (int i = 0; i < args.Length; i++)
                if (string.Equals(args[i], name, StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        private static int GetIntEnv(string name, int def)
        {
            string v = Environment.GetEnvironmentVariable(name);
            return int.TryParse(v, out int n) && n > 0 ? n : def;
        }
    }
}
#endif
