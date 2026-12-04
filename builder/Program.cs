using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;

namespace DofusBuild
{
    partial class Program
    {
        static string DotNetHost;
        static string CscDll;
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

            Force = HasFlag(args, "--force", "-Force", "--rebuild") || Environment.GetEnvironmentVariable("DOFUS_BUILD_FORCE") == "1";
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
            if (!File.Exists(Path.Combine(RepoRoot, "builder", "Program.cs")))
            {
                DirectoryInfo parentInfo = Directory.GetParent(RepoRoot);
                string parent = parentInfo == null ? null : parentInfo.FullName;
                if (parent != null && File.Exists(Path.Combine(parent, "builder", "Program.cs"))) RepoRoot = parent;
            }

            string desktopDir = Path.Combine(RepoRoot, "desktop");
            string ico = Path.Combine(RepoRoot, "app_icon.ico");
            string setupIco = Path.Combine(RepoRoot, "installer_icon.ico");
            string outFarm = Path.Combine(RepoRoot, "DofusFarm.exe");
            string outUninstall = Path.Combine(RepoRoot, "uninstall.exe");
            string outSetup = Path.Combine(RepoRoot, "setup.exe");

            BuildCache = ReadCache();
            PreBuildClean(RepoRoot);
            if (!RunCodegen()) return 3;
            if (!TryBuildGoProxy()) return 4;
            TryApplyClientPatches();
            TrySyncClientShims();

            string farmProject = Path.Combine(desktopDir, "DofusFarm.Desktop.csproj");
            string uninstallProject = Path.Combine(desktopDir, "DofusFarm.Uninstaller.csproj");
            Console.WriteLine("[1/3] Publishing the Windows desktop host...");
            if (!PublishCached(farmProject, outFarm, ico)) return 1;
            Console.WriteLine("[2/3] Publishing the uninstaller...");
            if (!PublishCached(uninstallProject, outUninstall, setupIco)) return 1;

            bool includeLegacyEmulator = HasFlag(args, "--include-legacy-emulator", "-LegacyEmulator")
                || Environment.GetEnvironmentVariable("INCLUDE_LEGACY_EMULATOR") == "1";
            Console.ForegroundColor = ConsoleColor.Cyan;
            Console.WriteLine("\n[3/3] Packaging release payload and compiling standalone setup.exe...");
            Console.ResetColor();
            if (!BuildStandaloneSetup(outSetup, setupIco, desktopDir, includeLegacyEmulator)) return 1;

            WriteManifest();
            Console.ForegroundColor = ConsoleColor.Green;
            Console.WriteLine("\n==========================================================");
            Console.WriteLine("   BUILD COMPLETE: STANDALONE RELEASE SUITE READY!        ");
            Console.WriteLine("==========================================================");
            Console.ResetColor();
            return 0;
        }

        static bool HasFlag(string[] args, params string[] names)
        {
            if (args == null) return false;
            foreach (string a in args)
                foreach (string n in names)
                    if (a.Equals(n, StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        static void PreBuildClean(string repoRoot)
        {
            foreach (string name in new[] { "DofusFarm", "dofus-net-proxy", "setup", "uninstall" })
            {
                try
                {
                    foreach (Process p in Process.GetProcessesByName(name))
                        using (p) { try { p.Kill(); p.WaitForExit(3000); } catch { } }
                }
                catch { }
            }
            foreach (string pattern in new[] { "*_DofusFarm.exe", "*_setup.exe", "*_uninstall.exe" })
            {
                try
                {
                    foreach (string file in Directory.GetFiles(repoRoot, pattern))
                        try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); } catch { }
                }
                catch { }
            }
        }
    }
}

