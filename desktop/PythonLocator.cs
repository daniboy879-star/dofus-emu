// PythonLocator.cs - find the interpreter this install should use.
//
// The original only knew Windows: runtimes\python\python.exe, %LOCALAPPDATA%\
// Programs\Python\Python3*, py.exe. On Linux every one of those is a miss, so
// callers that depend on it (the sentinel daemon, the AI panel) silently did
// nothing. The search order is now expressed through PlatformPaths, which keeps
// the Windows answers identical and adds the Linux ones.

using System;
using System.IO;
using System.Diagnostics;
using DofusFarm;

public static class PythonLocator
{
    /// <summary>
    /// Locate a Python interpreter.
    ///
    /// <paramref name="targetDir"/> is the install root when the caller knows it
    /// (the desktop host passes AppBaseDir); the executing directory is used
    /// otherwise so the CLI selftests resolve the same runtime.
    /// </summary>
    public static string Find(string targetDir = null)
    {
        string baseDir = !string.IsNullOrEmpty(targetDir)
            ? targetDir
            : AppDomain.CurrentDomain.BaseDirectory;

        // 1) A runtime shipped beside the install.
        foreach (string candidate in PlatformPaths.PythonCandidates(baseDir))
        {
            try { if (File.Exists(candidate)) return candidate; }
            catch (Exception ex) { Debug.WriteLine("[WARN] PythonLocator.Find: " + ex.Message); }
        }

        // 2) The repo/install root, which can be several levels above the binary
        //    when the host runs out of desktop/bin/<config>/<tfm>.
        string root = PlatformPaths.FindRoot(baseDir);
        if (!string.IsNullOrEmpty(root) && !string.Equals(root, baseDir, StringComparison.Ordinal))
        {
            foreach (string candidate in PlatformPaths.PythonCandidates(root))
            {
                try { if (File.Exists(candidate)) return candidate; }
                catch (Exception ex) { Debug.WriteLine("[WARN] PythonLocator.Find: " + ex.Message); }
            }
        }

        // 3) Windows-only per-user installs. Guarded so Linux never pays for it.
        if (PlatformPaths.IsWindows)
        {
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string pyPrograms = Path.Combine(localApp, "Programs", "Python");
            if (Directory.Exists(pyPrograms))
            {
                try
                {
                    foreach (string dir in Directory.GetDirectories(pyPrograms, "Python3*"))
                    {
                        string candidate = Path.Combine(dir, "python.exe");
                        if (File.Exists(candidate)) return candidate;
                    }
                }
                catch (Exception ex) { Debug.WriteLine("[WARN] PythonLocator.Find: " + ex.Message); }
            }
        }

        // 4) PATH.
        return PlatformPaths.FindPython(null);
    }
}
