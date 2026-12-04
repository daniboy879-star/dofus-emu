using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;

namespace DofusBuild
{
    partial class Program
    {
        static string DotNetHost;   // dotnet.exe publishing the SDK projects
        static string CscDll;       // selected SDK compiler, recorded in the manifest
        static string RepoRoot;
        static bool Force;
        static Dictionary<string, string> BuildCache;
        static int Main(string[] args)
        {
            Console.Title = "Dofus Farm Native Builder";
            Console.ForegroundColor = ConsoleColor.Cyan;
            Console.WriteLine("==========================================================");
            Console.WriteLine("   DOFUS TOUCH FARM NATIVE C# COMPILER & PACKAGER        ");
            Console.WriteLine("==========================================================");
            Console.ResetColor();

            // --force / -Force / DOFUS_BUILD_FORCE=1 rebuilds every layer even when the
            // cache says nothing changed. Publishing requires a .NET 10 SDK.
            if (args != null)
            {
                foreach (string a in args)
                {
                    if (a.Equals("--force", StringComparison.OrdinalIgnoreCase) ||
                        a.Equals("-Force", StringComparison.OrdinalIgnoreCase) ||
                        a.Equals("--rebuild", StringComparison.OrdinalIgnoreCase))
                        Force = true;
                }
            }
            if (Environment.GetEnvironmentVariable("DOFUS_BUILD_FORCE") == "1") Force = true;

            ResolveCompiler();
            if (DotNetHost == null || CscDll == null)
            {
                Console.Error.WriteLine("[ERROR] The Windows projects require the .NET 10 SDK or newer.");
                Console.Error.WriteLine("        Install it with: winget install Microsoft.DotNet.SDK.10");
                return 2;
            }
            Console.ForegroundColor = ConsoleColor.DarkGray;
            Console.WriteLine("Compiler: Roslyn csc.dll ({0})", CscDll);
            Console.WriteLine("SDK:      {0}", Path.GetFileName(Path.GetDirectoryName(Path.GetDirectoryName(Path.GetDirectoryName(CscDll)))));
            if (Force) Console.WriteLine("Cache:    disabled (--force)");
            Console.ResetColor();

            RepoRoot = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            // Build.exe may live in the root or the builder directory.
            if (!File.Exists(Path.Combine(RepoRoot, "builder", "Program.cs")) &&
                Directory.GetParent(RepoRoot) != null &&
                File.Exists(Path.Combine(Directory.GetParent(RepoRoot).FullName, "builder", "Program.cs")))
            {
                RepoRoot = Directory.GetParent(RepoRoot).FullName;
            }

            string desktopDir = Path.Combine(RepoRoot, "desktop");
            string ico = Path.Combine(RepoRoot, "app_icon.ico");
            string setupIco = Path.Combine(RepoRoot, "installer_icon.ico");
            string outFarm = Path.Combine(RepoRoot, "DofusFarm.exe");
            string outUninstall = Path.Combine(RepoRoot, "uninstall.exe");
            string outSetup = Path.Combine(RepoRoot, "setup.exe");

            BuildCache = ReadCache();
            PreBuildClean(RepoRoot);

            // The contract sources are generated from schema/*.schema.json. Regenerating
            // here means a schema edit can never ship a stale validator; if Python is
            // absent the checked-in output is used, but a *missing* output is fatal.
            if (!RunCodegen()) return 3;

            // 0. Compile Go Network Proxy if go.exe is available
            // The relay is part of the release: a failed `go build` used to print its
            // errors and carry on, producing a setup.exe whose proxy is missing.
            if (!TryBuildGoProxy()) return 4;

            // 0b. Apply client bundle patches (anti-detection, telemetry silencing, and engine stability)
            TryApplyClientPatches();

            // 0c. Synchronize client runtime shims across desktop and root distributions
            TrySyncClientShims();

            // The SDK project is the host's source/dependency authority. The legacy
            // GAC-only compile cannot resolve the shared System.Text.Json configuration.
            string farmProject = Path.Combine(desktopDir, "DofusFarm.Desktop.csproj");
            string uninstallProject = Path.Combine(desktopDir, "DofusFarm.Uninstaller.csproj");
            Console.WriteLine("[1/3] Publishing the Windows desktop host...");
            if (!PublishCached(farmProject, outFarm, ico)) return 1;
            Console.WriteLine("[2/3] Publishing the uninstaller...");
            if (!PublishCached(uninstallProject, outUninstall, setupIco)) return 1;

            // 3. Compile standalone setup.exe (by default standalone WebView2; legacy emulator excluded)
            bool includeLegacyEmulator = false;
            if (args != null)
            {
                foreach (string a in args)
                {
                    if (a.Equals("--include-legacy-emulator", StringComparison.OrdinalIgnoreCase) ||
                        a.Equals("-LegacyEmulator", StringComparison.OrdinalIgnoreCase))
                    {
                        includeLegacyEmulator = true;
                    }
                }
            }
            if (Environment.GetEnvironmentVariable("INCLUDE_LEGACY_EMULATOR") == "1")
            {
                includeLegacyEmulator = true;
            }

            Console.ForegroundColor = ConsoleColor.Cyan;
            Console.WriteLine("\n[3/3] Packaging release payload and compiling standalone setup.exe...");
            Console.ResetColor();
            if (!BuildStandaloneSetup(outSetup, setupIco, desktopDir, includeLegacyEmulator))
            {
                return 1;
            }

            WriteManifest();
            Console.ForegroundColor = ConsoleColor.Green;
            Console.WriteLine("\n==========================================================");
            Console.WriteLine("   BUILD COMPLETE: STANDALONE RELEASE SUITE READY!        ");
            Console.WriteLine("==========================================================");
            Console.ResetColor();
            return 0;
        }

        static void PreBuildClean(string repoRoot)
        {
            // 1. Terminate any running instances so Roslyn compiler can write to binaries without locks
            foreach (string name in new[] { "DofusFarm", "dofus-net-proxy", "setup", "uninstall" })
            {
                try
                {
                    foreach (Process p in Process.GetProcessesByName(name))
                    {
                        using (p)
                        {
                            try { p.Kill(); p.WaitForExit(3000); } catch { }
                        }
                    }
                }
                catch { }
            }

            // 2. Clean up any stale hidden Roslyn compiler temporary files (*_DofusFarm.exe, etc.)
            try
            {
                foreach (string file in Directory.GetFiles(repoRoot, "*_DofusFarm.exe"))
                {
                    try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); } catch { }
                }
                foreach (string file in Directory.GetFiles(repoRoot, "*_setup.exe"))
                {
                    try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); } catch { }
                }
                foreach (string file in Directory.GetFiles(repoRoot, "*_uninstall.exe"))
                {
                    try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); } catch { }
                }
            }
            catch { }
        }
    }
}
