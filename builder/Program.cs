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
        static string DotNetHost;   // dotnet.exe hosting csc.dll
        static string CscDll;       // Roslyn csc.dll
        static string FrameworkDir;  // folder holding mscorlib.dll, System.dll, ...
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
            // cache says nothing changed. No other flag exists: a build either has a
            // C# 6-capable compiler or it stops here.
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
                // The old builder fell back to .NET Framework csc.exe, which is C# 5.
                // desktop/ uses C# 6 syntax (null-conditional, string interpolation in
                // generated contracts), so that fallback could only ever produce a wall
                // of "invalid expression term" errors a hundred lines into the compile.
                // Failing here, with the fix in the message, is the whole point.
                Console.ForegroundColor = ConsoleColor.Red;
                Console.WriteLine("[ERROR] No C# 6-capable Roslyn compiler found.");
                Console.WriteLine("        desktop/ requires C# 6+; the .NET Framework csc.exe");
                Console.WriteLine("        fallback (C# 5) was removed on purpose.");
                Console.WriteLine("");
                Console.WriteLine("        Install the .NET SDK, then run compile.bat again:");
                Console.WriteLine("            winget install Microsoft.DotNet.SDK.8");
                Console.WriteLine("        or https://dotnet.microsoft.com/download");
                Console.WriteLine("");
                Console.WriteLine("        Looked for: dotnet.exe on PATH, %ProgramFiles%\\dotnet\\dotnet.exe,");
                Console.WriteLine("        and <dotnet>\\sdk\\*\\Roslyn\\bincore\\csc.dll");
                Console.ResetColor();
                return 2;
            }
            Console.ForegroundColor = ConsoleColor.DarkGray;
            Console.WriteLine("Compiler: Roslyn csc.dll ({0})", CscDll);
            Console.WriteLine("SDK:      {0}", Path.GetFileName(Path.GetDirectoryName(Path.GetDirectoryName(Path.GetDirectoryName(CscDll)))));
            if (Force) Console.WriteLine("Cache:    disabled (--force)");
            Console.ResetColor();

            RepoRoot = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            // Tracked as lowercase build.cs -- Windows is case-insensitive, a Linux
            // checkout is not. Use the name git actually stores.
            if (!File.Exists(Path.Combine(RepoRoot, "builder", "build.cs")) &&
                Directory.GetParent(RepoRoot) != null &&
                File.Exists(Path.Combine(Directory.GetParent(RepoRoot).FullName, "builder", "build.cs")))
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

            // 1. Compile DofusFarm.exe
            Console.ForegroundColor = ConsoleColor.Cyan;
            Console.WriteLine("\n[1/3] Compiling native C# DofusFarm.exe...");
            Console.ResetColor();
            var farmSources = new List<string>(12)
            {
                Path.Combine(desktopDir, "win32.cs"),
                Path.Combine(desktopDir, "hardware.cs"),
                Path.Combine(desktopDir, "DynamicVersionResolver.cs"),
                Path.Combine(desktopDir, "IClientBackend.cs"),
                Path.Combine(desktopDir, "localsecret.cs"),
                Path.Combine(desktopDir, "AccountIsolation.cs"),
                Path.Combine(desktopDir, "jsontext.cs"),
                Path.Combine(desktopDir, "uidispatcher.cs"),
                Path.Combine(desktopDir, "generated", "contracts.cs"),
                Path.Combine(desktopDir, "EmulatorBackend.cs"),
                Path.Combine(desktopDir, "WebView2ClientForm.cs"),
                Path.Combine(desktopDir, "clientbundle.cs"),
                Path.Combine(desktopDir, "uithread.cs"),
                Path.Combine(desktopDir, "WebView2Backend.cs"),
                Path.Combine(desktopDir, "agentbridge.cs"),
                Path.Combine(desktopDir, "farmengine.cs"),
                Path.Combine(desktopDir, "proxysupervisor.cs"),
                Path.Combine(desktopDir, "watchdog.cs"),
                Path.Combine(desktopDir, "prioritygovernor.cs"),
                Path.Combine(desktopDir, "aipanel.cs"),
                Path.Combine(desktopDir, "netsettings.cs"),
                Path.Combine(desktopDir, "NetPill.cs"),
                Path.Combine(desktopDir, "BootState.cs"),
                Path.Combine(desktopDir, "runtimesettings.cs"),
                Path.Combine(desktopDir, "Ini.cs"),
                Path.Combine(desktopDir, "PythonLocator.cs"),
                Path.Combine(desktopDir, "pages.cs"),
                Path.Combine(desktopDir, "mainform.cs"),
                Path.Combine(desktopDir, "program.cs")
            };
            // NOTE: kept C#5-compatible (no string interpolation) because this builder is
            // compiled with the .NET Framework 4.x csc.exe, which supports at most C# 5.
            string iconArg = File.Exists(ico) ? string.Format("\"/win32icon:{0}\" ", ico) : "";
            string farmArgs = string.Format(
                "/nologo /target:winexe /optimize+ {0}\"/out:{1}\" {2}\"{3}\"",
                iconArg, outFarm, RefArgs(), string.Join("\" \"", farmSources));

            if (NeedsBuild("DofusFarm.exe", farmSources, new string[] { ico }))
            {
                if (RunCsc(farmArgs) != 0)
                {
                    Console.ForegroundColor = ConsoleColor.Red;
                    Console.WriteLine("Failed to compile DofusFarm.exe");
                    Console.ResetColor();
                    return 1;
                }
                MarkBuilt("DofusFarm.exe", SourceSignature(farmSources, new string[] { ico }));
                Console.ForegroundColor = ConsoleColor.Green;
                Console.WriteLine("  [OK] DofusFarm.exe compiled ({0:N0} bytes)", new FileInfo(outFarm).Length);
                Console.ResetColor();
            }
            else
            {
                Console.WriteLine("  [cached] DofusFarm.exe is unchanged ({0:N0} bytes)", new FileInfo(outFarm).Length);
            }

            // 2. Compile uninstall.exe
            Console.ForegroundColor = ConsoleColor.Cyan;
            Console.WriteLine("\n[2/3] Compiling native C# uninstall.exe...");
            Console.ResetColor();
            string uninstallerCs = Path.Combine(desktopDir, "uninstaller.cs");
            string progressCs = Path.Combine(desktopDir, "ProgressBar.cs");
            string setupIconArg = File.Exists(setupIco) ? string.Format("\"/win32icon:{0}\" ", setupIco) : "";
            string uninstArgs = string.Format("/nologo /target:winexe /optimize+ {0}\"/out:{1}\" {2}\"{3}\" \"{4}\"",
                setupIconArg, outUninstall, RefArgs(), uninstallerCs, progressCs);

            List<string> uninstallSources = new List<string>();
            uninstallSources.Add(uninstallerCs);
            uninstallSources.Add(progressCs);
            if (NeedsBuild("uninstall.exe", uninstallSources, new string[] { setupIco }))
            {
                if (RunCsc(uninstArgs) != 0)
                {
                    Console.ForegroundColor = ConsoleColor.Red;
                    Console.WriteLine("Failed to compile uninstall.exe");
                    Console.ResetColor();
                    return 1;
                }
                MarkBuilt("uninstall.exe", SourceSignature(uninstallSources, new string[] { setupIco }));
                Console.ForegroundColor = ConsoleColor.Green;
                Console.WriteLine("  [OK] uninstall.exe compiled ({0:N0} bytes)", new FileInfo(outUninstall).Length);
                Console.ResetColor();
            }
            else
            {
                Console.WriteLine("  [cached] uninstall.exe is unchanged ({0:N0} bytes)", new FileInfo(outUninstall).Length);
            }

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
    }
}
