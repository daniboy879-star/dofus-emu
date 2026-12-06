using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;

namespace DofusFarm.Installation
{
    // The receipt describes the distribution at install time. Files that the owner
    // adds or changes (including model weights) are never removed by uninstall.
    internal static class InstallFiles
    {
        internal const string ReceiptName = ".dofusfarm-install.json";
        const string RecoverySuffix = ".dofusfarm-previous";
        static readonly StringComparer Names = OperatingSystem.IsWindows() ? StringComparer.OrdinalIgnoreCase : StringComparer.Ordinal;

        sealed class Receipt
        {
            public int Version { get; set; } = 1;
            public string Destination { get; set; }
            public Dictionary<string, string> Files { get; set; }
            public List<string> Directories { get; set; }
        }

        static string Full(string p) => Path.TrimEndingDirectorySeparator(Path.GetFullPath(p));
        static bool Same(string a, string b) => Names.Equals(Full(a), Full(b));

        internal static bool IsProtocolCommandFor(string command, string executable)
        {
            return command != null && command.StartsWith("\"" + executable + "\"", StringComparison.OrdinalIgnoreCase);
        }

        internal static void NoLinks(string path)
        {
            for (string p = Full(path); p != null; p = Path.GetDirectoryName(p))
            {
                try
                {
                    if ((File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0)
                        throw new IOException("Setup found a link or junction at " + p + ". Choose a local folder without links.");
                }
                catch (IOException ex) when (ex is FileNotFoundException || ex is DirectoryNotFoundException)
                {
                    // Setup can create missing components, but their existing parents must still be checked.
                    continue;
                }
            }
        }

        static string Root(string path)
        {
            if (string.IsNullOrWhiteSpace(path) || !Path.IsPathFullyQualified(path))
                throw new IOException("Choose a full path for the application folder.");
            string root = Full(path);
            if (Same(root, Path.GetPathRoot(root)) || (OperatingSystem.IsWindows() && root.StartsWith(@"\\")))
                throw new IOException("Choose a local application folder below the drive root.");
            foreach (var special in new[] { Environment.SpecialFolder.UserProfile, Environment.SpecialFolder.DesktopDirectory,
                Environment.SpecialFolder.MyDocuments, Environment.SpecialFolder.LocalApplicationData,
                Environment.SpecialFolder.ApplicationData, Environment.SpecialFolder.ProgramFiles, Environment.SpecialFolder.ProgramFilesX86,
                Environment.SpecialFolder.CommonApplicationData, Environment.SpecialFolder.Windows, Environment.SpecialFolder.System })
            {
                string reserved = Environment.GetFolderPath(special);
                if (reserved.Length > 0 && Same(root, reserved))
                    throw new IOException("Choose a dedicated application folder inside " + root);
            }
            if (OperatingSystem.IsWindows())
            {
                string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
                if (windows.Length != 0 && root.StartsWith(Full(windows) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    throw new IOException("Choose an application folder outside the Windows system directory.");
            }
            NoLinks(root);
            return root;
        }

        internal static string Under(string root, string relative)
        {
            var parts = relative.Replace('\\', '/').Split('/');
            if (parts.Any(p => p.Length == 0 || p == "." || p == ".." || p.Contains(':') ||
                    p.EndsWith('.') || p.EndsWith(' ') || p.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0))
                throw new IOException("Invalid relative installation path: " + relative);
            string path = Path.Combine(root, Path.Combine(parts));
            NoLinks(path);
            return path;
        }

        static string Hash(string path)
        {
            using var file = File.OpenRead(path);
            return Convert.ToHexString(SHA256.HashData(file));
        }

        static Receipt Read(string actual, string destination)
        {
            string marker = Under(actual, ReceiptName);
            if (!File.Exists(marker)) return null;
            var receipt = JsonSerializer.Deserialize<Receipt>(File.ReadAllText(marker));
            if (receipt == null || receipt.Version != 1 || receipt.Destination == null ||
                !Same(destination, receipt.Destination) || receipt.Files == null || receipt.Directories == null)
                throw new IOException("The installation receipt does not belong to " + destination);
            receipt.Files = new Dictionary<string, string>(receipt.Files, Names);
            foreach (var pair in receipt.Files)
            {
                // Check the syntax before touching anything. Links are checked at
                // use time so an unrelated junction cannot redirect cleanup.
                if (Names.Equals(pair.Key, ReceiptName) || pair.Value == null || pair.Value.Length != 64 ||
                    !pair.Value.All(Uri.IsHexDigit))
                    throw new IOException("Invalid installation receipt.");
            }
            return receipt;
        }

        static void Recover(string root)
        {
            string previous = root + RecoverySuffix;
            NoLinks(previous);
            if (!Directory.Exists(previous)) return;
            if (Read(previous, root) == null)
                throw new IOException("The installation recovery folder is already in use: " + previous);
            if (!Directory.Exists(root))
                Directory.Move(previous, root);
            else if (Read(root, root) != null)
                KeepBackup(previous, root);
            else
                throw new IOException("Setup found an incomplete update and an unrecognised destination. Existing files have been preserved.");
        }

        static void KeepBackup(string previous, string root) =>
            Directory.Move(previous, root + ".rollback." + Guid.NewGuid().ToString("N"));

        internal static string SelectTarget(string requested, string registered = null)
        {
            string root = Root(requested);
            Recover(root);
            if (File.Exists(root)) throw new IOException("The application destination is an existing file.");
            if (!Directory.Exists(root) || Read(root, root) != null || !Directory.EnumerateFileSystemEntries(root).Any())
                return root;
            // A legacy uninstaller recursively deletes its old directory. Put an upgrade
            // outside it. In a shared non-app folder, create a dedicated child instead.
            bool legacy = !string.IsNullOrEmpty(registered) && Same(root, registered) &&
                File.Exists(Under(root, "DofusFarm.exe"));
            string dedicated = legacy ? Root(root + "-Managed") : Under(root, "DofusFarm-App");
            if (File.Exists(dedicated)) throw new IOException("The managed application destination is an existing file.");
            Recover(dedicated);
            if (Directory.Exists(dedicated) && Read(dedicated, dedicated) == null &&
                Directory.EnumerateFileSystemEntries(dedicated).Any())
                throw new IOException("Choose an empty application folder. Both selected locations already contain files.");
            return dedicated;
        }

        internal static void RequireClosed(string root)
        {
            root = Root(root);
            string prefix = root + Path.DirectorySeparatorChar;
            foreach (string name in new[] { "DofusFarm", "dofus-net-proxy", "qemu-system-x86_64", "emulator", "adb", "python", "pythonw" })
            {
                foreach (var process in Process.GetProcessesByName(name))
                {
                    using (process)
                    {
                        string path;
                        try { path = process.MainModule?.FileName; }
                        catch (System.ComponentModel.Win32Exception) { continue; }
                        catch (InvalidOperationException) { continue; }
                        if (path != null && path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                            throw new IOException("Close " + name + " from this installation and try again.");
                    }
                }
            }
        }

        internal static string NewImage(string root)
        {
            string parent = Path.GetDirectoryName(Root(root));
            Directory.CreateDirectory(parent);
            string image = Path.Combine(parent, ".dofusfarm-setup-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(image);
            return image;
        }

        // Do not enumerate through links. The existing install remains intact if
        // a directory cannot be read or a link needs its owner's attention.
        static IEnumerable<string> Tree(string root)
        {
            foreach (string item in Directory.EnumerateFileSystemEntries(root))
            {
                NoLinks(item);
                yield return item;
                if (Directory.Exists(item))
                    foreach (string child in Tree(item)) yield return child;
            }
        }

        static string Relative(string root, string path) => Path.GetRelativePath(root, path).Replace('\\', '/');

        internal static void Activate(string destination, string image)
        {
            string root = Root(destination);
            Recover(root);
            var prior = Read(root, root);
            var next = new Receipt { Destination = root, Files = new Dictionary<string, string>(Names), Directories = new List<string>() };
            foreach (string path in Tree(image))
            {
                string name = Relative(image, path);
                if (Names.Equals(name, ReceiptName)) throw new IOException("The payload contains a reserved installation filename.");
                if (Directory.Exists(path)) next.Directories.Add(name);
                else next.Files.Add(name, Hash(path));
            }

            bool exists = Directory.Exists(root);
            if (exists && prior == null && Directory.EnumerateFileSystemEntries(root).Any())
                throw new IOException("The destination now contains files. Reselect the install folder.");
            if (prior != null)
            {
                var priorDirectories = new HashSet<string>(prior.Directories, Names);
                foreach (string old in Tree(root))
                {
                    string name = Relative(root, old);
                    if (Names.Equals(name, ReceiptName)) continue;
                    string target = Under(image, name);
                    if (Directory.Exists(old))
                    {
                        // Only directories outside the previous distribution
                        // belong to the user when empty.
                        if (!priorDirectories.Contains(name))
                        {
                            Directory.CreateDirectory(target);
                            next.Directories.RemoveAll(d => Names.Equals(d, name));
                        }
                        continue;
                    }
                    if (prior.Files.TryGetValue(name, out var packaged) && Names.Equals(Hash(old), packaged))
                        continue;
                    // A local edit supersedes its packaged default. Never acquire
                    // ownership of the preserved copy when uninstall runs later.
                    if (next.Files.ContainsKey(name) && (name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ||
                        name.EndsWith(".dll", StringComparison.OrdinalIgnoreCase) || name.EndsWith(".py", StringComparison.OrdinalIgnoreCase) ||
                        name.EndsWith(".js", StringComparison.OrdinalIgnoreCase)))
                        throw new IOException("Local changes to application code would be overwritten: " + name +
                            ". Back up your edits or select a new application folder.");
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    File.Copy(old, target, true);
                    next.Files.Remove(name);
                }
            }
            File.WriteAllText(Under(image, ReceiptName), JsonSerializer.Serialize(next));
            string backup = root + RecoverySuffix;
            if (prior != null) Directory.Move(root, backup);
            else if (exists) Directory.Delete(root, false);
            try { Directory.Move(image, root); }
            catch
            {
                if (prior != null && !Directory.Exists(root)) Directory.Move(backup, root);
                throw;
            }
            if (prior != null) KeepBackup(backup, root);
        }

        // Return false for a pre-receipt installation. Unregistering that app
        // is safe, but its directory may contain arbitrary original files.
        internal static bool Remove(string destination)
        {
            string root = Root(destination);
            Recover(root);
            var receipt = Read(root, root);
            if (receipt == null) return false;
            // Validate every entry before performing any deletions.
            var files = receipt.Files.Select(p => (Path: Under(root, p.Key), Hash: p.Value)).ToList();
            var dirs = receipt.Directories.Select(d => Under(root, d)).OrderByDescending(d => d.Length).ToList();
            foreach (var file in files)
            {
                NoLinks(file.Path);
                if (File.Exists(file.Path) && Names.Equals(Hash(file.Path), file.Hash))
                {
                    NoLinks(file.Path);
                    File.Delete(file.Path);
                }
            }
            foreach (string dir in dirs)
            {
                NoLinks(dir);
                if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any()) Directory.Delete(dir);
            }
            File.Delete(Under(root, ReceiptName));
            if (!Directory.EnumerateFileSystemEntries(root).Any()) Directory.Delete(root);
            return true;
        }
    }
}
