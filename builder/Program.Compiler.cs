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
        // Locate dotnet.exe / csc.exe without hardcoded paths.
        static void ResolveCompiler()
        {
            // --- Preferred: Roslyn csc.dll from any installed .NET SDK (newest wins) ---
            string dotnet = FindOnPath("dotnet.exe");
            if (dotnet == null)
            {
                string candidate = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
                    "dotnet", "dotnet.exe");
                if (File.Exists(candidate)) dotnet = candidate;
            }
            if (dotnet != null)
            {
                string sdkRoot = Path.Combine(Path.GetDirectoryName(dotnet), "sdk");
                if (Directory.Exists(sdkRoot))
                {
                    string bestVer = null, bestCsc = null;
                    foreach (string verDir in Directory.GetDirectories(sdkRoot))
                    {
                        string cscdll = Path.Combine(verDir, "Roslyn", "bincore", "csc.dll");
                        if (!File.Exists(cscdll)) continue;
                        if (bestVer == null || string.CompareOrdinal(Path.GetFileName(verDir), bestVer) > 0)
                        { bestVer = Path.GetFileName(verDir); bestCsc = cscdll; }
                    }
                    if (bestCsc != null) { DotNetHost = dotnet; CscDll = bestCsc; }
                }
            }

                // No legacy fallback: see the fail-fast block in Main.
            FrameworkDir = FindFrameworkDir();
        }

        // Candidate roots for the .NET Framework install (64-bit preferred).
        static string FrameworkCandidatesRoot()
        {
            string windir = Environment.GetEnvironmentVariable("windir");
            if (string.IsNullOrEmpty(windir)) windir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            string f64 = Path.Combine(windir, "Microsoft.NET", "Framework64");
            if (Directory.Exists(f64)) return f64;
            string f32 = Path.Combine(windir, "Microsoft.NET", "Framework");
            if (Directory.Exists(f32)) return f32;
            return null;
        }

        static string FindOnPath(string exe)
        {
            string pathVar = Environment.GetEnvironmentVariable("PATH");
            if (string.IsNullOrEmpty(pathVar)) return null;
            foreach (string dir in pathVar.Split(new[] { ';' }, StringSplitOptions.RemoveEmptyEntries))
            {
                try
                {
                    string candidate = Path.Combine(dir.Trim(), exe);
                    if (File.Exists(candidate)) return candidate;
                }
                catch { }
            }
            return null;
        }

        // Highest-version .NET Framework 4.x directory (holds mscorlib.dll, System.dll, ...).
        static string FindFrameworkDir()
        {
            string root = FrameworkCandidatesRoot();
            if (root == null) return null;
            string best = null;
            foreach (string v in Directory.GetDirectories(root))
            {
                if (!File.Exists(Path.Combine(v, "mscorlib.dll"))) continue;
                if (best == null || string.CompareOrdinal(v, best) > 0) best = v;
            }
            return best;
        }

        // Reference-assembly argument list shared by every compile step.
        // Roslyn needs explicit full paths (it does not search the legacy GAC),
        // so each name is resolved from the Framework dir or the GAC at runtime.
        static string RefArgs(bool needMicrosoftCSharp = false)
        {
            List<string> names = new List<string>
            {
                "mscorlib.dll", "System.dll", "System.Core.dll", "System.Drawing.dll",
                "System.Windows.Forms.dll", "System.Management.dll",
                "System.IO.Compression.dll", "System.IO.Compression.FileSystem.dll",
                // The AI panel talks to the brain daemon through one shared HttpClient
                // (desktop/aipanel.cs), which lives here rather than in System.dll.
                "System.Net.Http.dll"
            };
            if (needMicrosoftCSharp) names.Add("Microsoft.CSharp.dll");

            List<string> parts = new List<string>();
            // Roslyn: reference the .NET Framework runtime assemblies explicitly
            // so the produced binaries still target .NET Framework 4.x.
            parts.Add("/nostdlib+");
            foreach (string n in names)
            {
                string p = ResolveFrameworkAssembly(n);
                if (p != null) parts.Add(string.Format("\"/r:{0}\"", p));
            }

            // Reference WebView2 assemblies
            string wvCore = Path.Combine(RepoRoot, "desktop", "lib", "webview2", "Microsoft.Web.WebView2.Core.dll");
            if (!File.Exists(wvCore)) wvCore = Path.Combine(RepoRoot, "Microsoft.Web.WebView2.Core.dll");
            if (File.Exists(wvCore)) parts.Add(string.Format("\"/r:{0}\"", wvCore));

            string wvWinForms = Path.Combine(RepoRoot, "desktop", "lib", "webview2", "Microsoft.Web.WebView2.WinForms.dll");
            if (!File.Exists(wvWinForms)) wvWinForms = Path.Combine(RepoRoot, "Microsoft.Web.WebView2.WinForms.dll");
            if (File.Exists(wvWinForms)) parts.Add(string.Format("\"/r:{0}\"", wvWinForms));

            return string.Join(" ", parts.ToArray()) + " ";
        }

        static string ResolveFrameworkAssembly(string name)
        {
            // 1. Framework dir (...\v4.0.30319\<name>)
            if (FrameworkDir != null)
            {
                string p = Path.Combine(FrameworkDir, name);
                if (File.Exists(p)) return p;
            }
            // 2. GAC_MSIL (...\assembly\GAC_MSIL\<Name>\<ver>\<Name>.dll)
            string windir = Environment.GetEnvironmentVariable("windir");
            if (string.IsNullOrEmpty(windir)) windir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            string gac = Path.Combine(windir, "Microsoft.NET", "assembly", "GAC_MSIL",
                Path.GetFileNameWithoutExtension(name));
            if (Directory.Exists(gac))
            {
                foreach (string v in Directory.GetDirectories(gac))
                {
                    string p = Path.Combine(v, name);
                    if (File.Exists(p)) return p;
                }
            }
            return null;
        }

        // Route a compile through whichever compiler was resolved.
        static int RunCsc(string args)
        {
            // Roslyn is the only path here; Main refused to start without it.
            return Run(DotNetHost, string.Format("\"{0}\" {1}", CscDll, args));
        }

        static int Run(string exe, string args, string workingDir = null)
        {
            ProcessStartInfo psi = new ProcessStartInfo
            {
                FileName = exe,
                Arguments = args,
                WorkingDirectory = string.IsNullOrEmpty(workingDir) ? RepoRoot : workingDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardError = true,
                RedirectStandardOutput = true
            };
            using (Process p = Process.Start(psi))
            {
                // Async reads prevent pipe-buffer deadlock on large compiler output.
                Task<string> outTask = Task<string>.Factory.StartNew(
                    delegate (object o) { return ((Process)o).StandardOutput.ReadToEnd(); }, p);
                Task<string> errTask = Task<string>.Factory.StartNew(
                    delegate (object o) { return ((Process)o).StandardError.ReadToEnd(); }, p);
                p.WaitForExit();
                if (p.ExitCode != 0)
                {
                    string outText = outTask.Result;
                    string errText = errTask.Result;
                    if (!string.IsNullOrEmpty(outText)) Console.WriteLine(outText);
                    if (!string.IsNullOrEmpty(errText)) Console.WriteLine(errText);
                }
                return p.ExitCode;
            }
        }


        // -- incremental cache -------------------------------------------------

        // A layer is rebuilt only when its *inputs* changed. The signature is built
        // from (path, length, last-write ticks) rather than a content hash because the
        // embedded runtime is thousands of files and hashing it on every compile would
        // cost more than the compile it is trying to skip. The manifest records the
        // content hashes; this records whether the work is necessary.
        static string SourceSignature(IEnumerable<string> sources, IEnumerable<string> extras)
        {
            List<string> parts = new List<string>();
            if (DotNetHost != null) parts.Add("csc:" + CscDll + ":" + StampOf(CscDll));
            if (sources != null)
            {
                foreach (string source in sources)
                {
                    if (Directory.Exists(source)) parts.Add(TreeSignature(source));
                    else parts.Add(FileStamp(source));
                }
            }
            if (extras != null)
            {
                foreach (string extra in extras) parts.Add(FileStamp(extra));
            }
            parts.Sort(StringComparer.Ordinal);
            using (SHA256 sha = SHA256.Create())
            {
                byte[] digest = sha.ComputeHash(Encoding.UTF8.GetBytes(string.Join("\n", parts.ToArray())));
                return BitConverter.ToString(digest).Replace("-", "").ToLowerInvariant();
            }
        }

        static string FileStamp(string path)
        {
            try
            {
                FileInfo info = new FileInfo(path);
                if (!info.Exists) return "missing:" + path;
                return path.Replace('\\', '/') + "|" + info.Length + "|" + info.LastWriteTimeUtc.Ticks;
            }
            catch
            {
                return "error:" + path;
            }
        }

        static string StampOf(string path)
        {
            return FileStamp(path);
        }

        static string TreeSignature(string directory)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append("tree:").Append(directory.Replace('\\', '/')).Append("\n");
            try
            {
                List<string> files = new List<string>(Directory.GetFiles(directory, "*", SearchOption.AllDirectories));
                files.Sort(StringComparer.Ordinal);
                foreach (string file in files)
                {
                    if (IsCacheNoise(file)) continue;
                    sb.Append(file.Substring(directory.Length).Replace('\\', '/')).Append('|')
                      .Append(StampOf(file)).Append('\n');
                }
            }
            catch (Exception ex)
            {
                sb.Append("error:").Append(ex.GetType().Name).Append('\n');
            }
            using (SHA256 sha = SHA256.Create())
            {
                byte[] digest = sha.ComputeHash(Encoding.UTF8.GetBytes(sb.ToString()));
                return BitConverter.ToString(digest).Replace("-", "").ToLowerInvariant();
            }
        }

        static bool IsCacheNoise(string path)
        {
            string p = path.Replace('\\', '/');
            return p.IndexOf("/__pycache__/", StringComparison.OrdinalIgnoreCase) >= 0
                || p.IndexOf("/.pytest_cache/", StringComparison.OrdinalIgnoreCase) >= 0
                || p.IndexOf("/.venv/", StringComparison.OrdinalIgnoreCase) >= 0
                || p.EndsWith(".pyc", StringComparison.OrdinalIgnoreCase)
                || p.EndsWith(".log", StringComparison.OrdinalIgnoreCase)
                || p.EndsWith(".tmp", StringComparison.OrdinalIgnoreCase);
        }

        static string CachePath { get { return Path.Combine(RepoRoot, ".build-cache.txt"); } }

        static Dictionary<string, string> ReadCache()
        {
            Dictionary<string, string> cache = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            try
            {
                if (!File.Exists(CachePath)) return cache;
                foreach (string line in File.ReadAllLines(CachePath))
                {
                    int bar = line.IndexOf('|');
                    if (bar > 0) cache[line.Substring(0, bar)] = line.Substring(bar + 1);
                }
            }
            catch { }
            return cache;
        }

        static void WriteCache()
        {
            if (BuildCache == null) return;
            List<string> lines = new List<string>();
            foreach (KeyValuePair<string, string> pair in BuildCache) lines.Add(pair.Key + "|" + pair.Value);
            lines.Sort(StringComparer.OrdinalIgnoreCase);
            try { File.WriteAllLines(CachePath, lines.ToArray()); } catch { }
        }

        static string OutputStamp(string output)
        {
            string path = Path.Combine(RepoRoot, output);
            try
            {
                FileInfo info = new FileInfo(path);
                if (!info.Exists) return "missing";
                return info.Length + ":" + info.LastWriteTimeUtc.Ticks;
            }
            catch { return "missing"; }
        }

        static bool NeedsBuild(string output, IList<string> sources, IList<string> extras)
        {
            if (Force) return true;
            string path = Path.Combine(RepoRoot, output);
            if (!File.Exists(path)) return true;
            string previous;
            if (BuildCache == null || !BuildCache.TryGetValue(output, out previous)) return true;
            string[] pieces = previous.Split('|');
            if (pieces.Length != 2) return true;
            if (!string.Equals(pieces[0], SourceSignature(sources, extras), StringComparison.Ordinal)) return true;
            // The output must still be the file the cache recorded: a cleaned or
            // half-written binary is not a cache hit even when the sources match.
            return !string.Equals(pieces[1], OutputStamp(output), StringComparison.Ordinal);
        }

        static void MarkBuilt(string output, string signature)
        {
            if (BuildCache == null) BuildCache = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            BuildCache[output] = signature + "|" + OutputStamp(output);
            WriteCache();
        }

        // -- reproducible manifest --------------------------------------------

        // What actually left this machine, as hashes. `build-manifest.json` is written
        // last and is deterministic: sorted keys, invariant formatting, no timestamps,
        // so two builds of the same tree produce the same document.
        static void WriteManifest()
        {
            StringBuilder sb = new StringBuilder();
            sb.Append("{\n  \"version\": 1,\n");
            sb.Append("  \"compiler\": {\"host\": ").Append(JsonQuoteText(DotNetHost ?? ""))
              .Append(", \"csc\": ").Append(JsonQuoteText(CscDll ?? ""))
              .Append(", \"csc_sha256\": ").Append(JsonQuoteText(Sha256Of(CscDll)))
              .Append("},\n");
            sb.Append("  \"binaries\": {\n");
            string[] binaries = new string[] { "DofusFarm.exe", "uninstall.exe", "setup.exe", "dofus-net-proxy.exe" };
            for (int i = 0; i < binaries.Length; i++)
            {
                string file = Path.Combine(RepoRoot, binaries[i]);
                sb.Append("    ").Append(JsonQuoteText(binaries[i])).Append(": {\"sha256\": ")
                  .Append(JsonQuoteText(Sha256Of(file)))
                  .Append(", \"bytes\": ").Append(File.Exists(file) ? new FileInfo(file).Length.ToString() : "0")
                  .Append("}").Append(i + 1 < binaries.Length ? "," : "").Append("\n");
            }
            sb.Append("  },\n  \"layers\": {\n");
            string[] layers = new string[] { "runtimes/python", "desktop/client/www" };
            for (int i = 0; i < layers.Length; i++)
            {
                string dir = Path.Combine(RepoRoot, layers[i].Replace('/', Path.DirectorySeparatorChar));
                long files, bytes;
                string digest = TreeDigest(dir, out files, out bytes);
                sb.Append("    ").Append(JsonQuoteText(layers[i])).Append(": {\"sha256\": ")
                  .Append(JsonQuoteText(digest)).Append(", \"files\": ").Append(files)
                  .Append(", \"bytes\": ").Append(bytes).Append("}")
                  .Append(i + 1 < layers.Length ? "," : "").Append("\n");
            }
            sb.Append("  }\n}\n");
            string body = sb.ToString();
            string root = Sha256Text(body);
            string withRoot = body.Substring(0, body.Length - 2) + ",\n  \"root\": "
                + JsonQuoteText(root) + "\n}\n";
            string target = Path.Combine(RepoRoot, "builder", "build-manifest.json");
            try
            {
                File.WriteAllText(target, withRoot, new UTF8Encoding(false));
                Console.WriteLine("  [OK] build manifest: builder/build-manifest.json (root {0})", root.Substring(0, 16));
            }
            catch (Exception ex)
            {
                Console.WriteLine("  [WARN] could not write the build manifest: " + ex.Message);
            }
        }

        static string TreeDigest(string directory, out long files, out long bytes)
        {
            files = 0;
            bytes = 0;
            List<string> lines = new List<string>();
            try
            {
                if (Directory.Exists(directory))
                {
                    List<string> found = new List<string>(Directory.GetFiles(directory, "*", SearchOption.AllDirectories));
                    found.Sort(StringComparer.Ordinal);
                    foreach (string file in found)
                    {
                        if (IsCacheNoise(file)) continue;
                        FileInfo info = new FileInfo(file);
                        lines.Add(file.Substring(directory.Length).Replace('\\', '/') + "|"
                            + info.Length + "|" + Sha256Of(file));
                        files++;
                        bytes += info.Length;
                    }
                }
            }
            catch { }
            return Sha256Text(string.Join("\n", lines.ToArray()));
        }

        static string Sha256Of(string path)
        {
            try
            {
                if (string.IsNullOrEmpty(path) || !File.Exists(path)) return "";
                using (SHA256 sha = SHA256.Create())
                using (FileStream stream = File.OpenRead(path))
                {
                    return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
                }
            }
            catch { return ""; }
        }

        static string Sha256Text(string text)
        {
            using (SHA256 sha = SHA256.Create())
            {
                return BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(text))).Replace("-", "").ToLowerInvariant();
            }
        }

        static string JsonQuoteText(string text)
        {
            if (text == null) return "\"\"";
            StringBuilder sb = new StringBuilder(text.Length + 2);
            sb.Append('"');
            foreach (char c in text)
            {
                if (c == '"' || c == '\\') { sb.Append('\\'); sb.Append(c); }
                else if (c == '\n') sb.Append("\\n");
                else if (c == '\r') sb.Append("\\r");
                else if (c == '\t') sb.Append("\\t");
                else if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4"));
                else sb.Append(c);
            }
            sb.Append('"');
            return sb.ToString();
        }

        // -- schema codegen ----------------------------------------------------

        static bool RunCodegen()
        {
            string script = Path.Combine(RepoRoot, "tools", "codegen_schemas.py");
            string generated = Path.Combine(RepoRoot, "desktop", "generated", "contracts.cs");
            if (!File.Exists(script))
            {
                return File.Exists(generated);
            }
            string python = FindOnPath("python.exe");
            if (python == null) python = FindOnPath("python3.exe");
            if (python == null)
            {
                if (File.Exists(generated))
                {
                    Console.ForegroundColor = ConsoleColor.Yellow;
                    Console.WriteLine("  [WARN] python.exe not found; using the checked-in generated contracts");
                    Console.ResetColor();
                    return true;
                }
                Console.ForegroundColor = ConsoleColor.Red;
                Console.WriteLine("[ERROR] no Python interpreter for tools/codegen_schemas.py and no generated contracts");
                Console.ResetColor();
                return false;
            }
            Console.ForegroundColor = ConsoleColor.Cyan;
            Console.WriteLine("\n[0/3] Regenerating cross-language contracts (tools/codegen_schemas.py)...");
            Console.ResetColor();
            int code = Run(python, string.Format("\"{0}\"", script), RepoRoot);
            if (code == 0) return true;
            Console.ForegroundColor = ConsoleColor.Red;
            Console.WriteLine("[ERROR] contract codegen failed (exit {0})", code);
            Console.ResetColor();
            return false;
        }
    }
}
