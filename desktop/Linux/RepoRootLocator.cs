using System;
using System.IO;

namespace DofusFarm.Engine
{
    internal static class RepoRootLocator
    {
        public static string Resolve()
        {
            try
            {
                string env = Environment.GetEnvironmentVariable("DOFUS_RIG_ROOT");
                if (!string.IsNullOrWhiteSpace(env))
                {
                    env = Path.GetFullPath(env.Trim());
                    if (IsRepoRoot(env)) return env;
                }
            }
            catch { }

            try
            {
                string cfg = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                    "dofus-rig", "repo_root");
                if (File.Exists(cfg))
                {
                    string p = File.ReadAllText(cfg).Trim();
                    if (!string.IsNullOrWhiteSpace(p))
                    {
                        p = Path.GetFullPath(p);
                        if (IsRepoRoot(p)) return p;
                    }
                }
            }
            catch { }

            string fromBase = WalkUpForRepo(AppContext.BaseDirectory);
            if (fromBase != null) return fromBase;
            string fromCwd = WalkUpForRepo(Directory.GetCurrentDirectory());
            if (fromCwd != null) return fromCwd;
            return Directory.GetCurrentDirectory();
        }

        public static bool IsRepoRoot(string dir)
        {
            try
            {
                return !string.IsNullOrWhiteSpace(dir)
                    && Directory.Exists(dir)
                    && (File.Exists(Path.Combine(dir, "tools", "linux-web-server.js"))
                        || File.Exists(Path.Combine(dir, "DofusFarm.Desktop.csproj"))
                        || File.Exists(Path.Combine(dir, "tools", "sync_client_build.py")));
            }
            catch { return false; }
        }

        public static string WalkUpForRepo(string start)
        {
            try
            {
                string dir = Path.GetFullPath(start);
                for (int i = 0; i < 10; i++)
                {
                    if (IsRepoRoot(dir)) return dir;
                    var parent = Directory.GetParent(dir);
                    if (parent == null) break;
                    dir = parent.FullName;
                }
            }
            catch { }
            return null;
        }
    }
}
