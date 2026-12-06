using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;

namespace DofusFarm.Engine
{
    // Files in these manifests have opaque version tokens. A receipt is the flat
    // path-to-token map shared with previous desktop and web updater releases.
    internal static class BundleRelease
    {
        internal const string Receipt = "client_version.json";
        internal const string Backup = "build/script.js.bak";
        private const string Work = ".client-bundle-update";
        private const string Journal = Work + "/pending.json";
        private const string Owner = "desktop-bundle-release-v1";
        private static readonly StringComparer Portable = StringComparer.OrdinalIgnoreCase;
        private static readonly HashSet<string> Reserved = new(Portable)
        {
            Receipt, Backup, "manifest.json", "build_stamp.json", "assetsVersions.json",
            "index.html", "standalone.html", "cordova.js", "cordova_plugins.js",
            "js/autoupdate.js", "js/cdn-relay-shim.js", "js/compat-shim.js",
            "js/cordova-standalone-shim.js", "js/linux-input.js"
        };

        internal static Dictionary<string, string> ParseManifest(string json)
        {
            using var doc = JsonDocument.Parse(json);
            JsonElement root = doc.RootElement;
            if (root.ValueKind == JsonValueKind.Object && TryProperty(root, "files", out var files))
                return ReadEntries(files);
            if (root.ValueKind == JsonValueKind.Array) return ReadEntries(root);
            throw new InvalidDataException("Manifest has no files collection.");
        }

        private static bool TryProperty(JsonElement obj, string name, out JsonElement value)
        {
            value = default;
            bool found = false;
            foreach (var property in obj.EnumerateObject())
            {
                if (!property.NameEquals(name)) continue;
                if (found) throw new InvalidDataException("Duplicate JSON field " + name);
                value = property.Value;
                found = true;
            }
            return found;
        }

        private static Dictionary<string, string> ReadEntries(JsonElement files)
        {
            var entries = new Dictionary<string, string>(StringComparer.Ordinal);
            var paths = new HashSet<string>(Portable);
            var directories = new HashSet<string>(Portable);
            void Add(string key, JsonElement value)
            {
                string path = key;
                if (value.ValueKind == JsonValueKind.Object)
                {
                    if (TryProperty(value, "filename", out var file))
                        path = file.ValueKind == JsonValueKind.String ? file.GetString() : null;
                    if (!TryProperty(value, "version", out var version))
                        throw new InvalidDataException("Missing asset version.");
                    value = version;
                }
                ValidateAssetName(path);
                string token = value.ValueKind == JsonValueKind.String ? value.GetString() : null;
                if (string.IsNullOrWhiteSpace(token) || token.Any(char.IsControl))
                    throw new InvalidDataException("Invalid version for " + path);
                if (!paths.Add(path) || directories.Contains(path))
                    throw new InvalidDataException("Duplicate or conflicting asset path: " + path);
                for (int slash = path.IndexOf('/'); slash >= 0; slash = path.IndexOf('/', slash + 1))
                {
                    string directory = path.Substring(0, slash);
                    if (paths.Contains(directory))
                        throw new InvalidDataException("Asset is also a directory: " + directory);
                    directories.Add(directory);
                }
                entries.Add(path, token);
            }

            if (files.ValueKind == JsonValueKind.Object)
            {
                var keys = new HashSet<string>(StringComparer.Ordinal);
                foreach (var entry in files.EnumerateObject())
                {
                    if (!keys.Add(entry.Name)) throw new InvalidDataException("Duplicate manifest key.");
                    Add(entry.Name, entry.Value);
                }
            }
            else if (files.ValueKind == JsonValueKind.Array)
            {
                foreach (var entry in files.EnumerateArray()) Add(null, entry);
            }
            else throw new InvalidDataException("Invalid files collection.");
            if (entries.Count == 0) throw new InvalidDataException("Empty files collection.");
            return entries;
        }

        internal static Dictionary<string, string> ReadReceipt(string root, Action<string> log)
        {
            string file = Target(root, Receipt);
            if (!File.Exists(file)) return new Dictionary<string, string>();
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(file));
                var entries = doc.RootElement;
                if (entries.ValueKind == JsonValueKind.Object && TryProperty(entries, "files", out var wrapped)
                    && (wrapped.ValueKind == JsonValueKind.Object || wrapped.ValueKind == JsonValueKind.Array))
                    entries = wrapped;
                return ReadEntries(entries);
            }
            catch (Exception ex) when (ex is JsonException || ex is InvalidDataException)
            {
                log?.Invoke("[UPDATER] invalid local receipt; rechecking every asset: " + ex.Message);
                return new Dictionary<string, string>();
            }
        }

        internal static void ValidateAssetName(string path)
        {
            if (string.IsNullOrWhiteSpace(path) || Reserved.Contains(path))
                throw new InvalidDataException("Reserved or empty asset path.");
            foreach (string canonical in new[] { "build/script.js", "build/styles-native.css" })
                if (Portable.Equals(path, canonical) && path != canonical)
                    throw new InvalidDataException("Non-portable spelling for " + canonical);
            foreach (string part in path.Split('/'))
            {
                if (part.Length == 0 || part[0] == '.' || part[part.Length - 1] == '.'
                    || part[part.Length - 1] == ' ' || part.IndexOfAny("\\:*?\"<>|%#".ToCharArray()) >= 0
                    || part.Any(char.IsControl))
                    throw new InvalidDataException("Unsafe asset path: " + path);
                string name = part.Split('.')[0].TrimEnd().ToUpperInvariant();
                if (name == "CON" || name == "PRN" || name == "AUX" || name == "NUL" || name == "CLOCK$"
                    || (name.Length == 4 && (name.StartsWith("COM") || name.StartsWith("LPT"))
                         && "123456789¹²³".Contains(name[3])))
                    throw new InvalidDataException("Reserved device name in asset path: " + path);
            }
        }

        // These checks apply to live files, downloaded candidates and rollback
        // files. File.Exists alone misses a dangling link at the destination.
        internal static string Target(string root, string relative)
        {
            string path = Path.GetFullPath(root);
            CheckLink(path);
            foreach (string part in relative.Split('/'))
            {
                if (part.Length == 0 || part == "." || part == ".." || Path.GetFileName(part) != part)
                    throw new InvalidDataException("Invalid bundle path.");
                path = Path.Combine(path, part);
                CheckLink(path);
            }
            return path;
        }

        private static void CheckLink(string path)
        {
            FileAttributes attributes;
            try { attributes = File.GetAttributes(path); }
            catch (FileNotFoundException) { return; }
            catch (DirectoryNotFoundException) { return; }
            if ((attributes & FileAttributes.ReparsePoint) != 0)
                throw new InvalidDataException("Refusing a linked bundle path: " + path);
        }

        // The companion web updater takes the same per-www lease. A complete
        // PID/nonce marker appears atomically, even if its creator is interrupted.
        private const string LockName = ".client-update-lock";

        internal static IDisposable Lock(string root, bool readOnlyIfIdle = false)
        {
            string owner = Environment.ProcessId + "-" + Guid.NewGuid().ToString("D");
            string lease = Target(root, LockName);
            string candidate = Target(root, LockName + "-" + owner);
            try
            {
                Directory.CreateDirectory(candidate);
                File.WriteAllText(Path.Combine(candidate, owner), "");
                for (int attempt = 0; attempt < 2; attempt++)
                {
                    try { Directory.Move(candidate, lease); return new Guard(lease, owner); }
                    catch (IOException) when (Directory.Exists(lease))
                    {
                        if (attempt != 0 || !RemoveAbandonedLease(lease))
                            throw new IOException("Another process is updating the bundle.");
                    }
                }
                throw new IOException("Could not acquire the bundle update lock.");
            }
            catch (UnauthorizedAccessException) when (readOnlyIfIdle && Idle(root))
            {
                // A healthy read-only installation can still inspect the manifest.
                return null;
            }
            finally
            {
                if (Directory.Exists(candidate)) RemoveLease(candidate, owner);
            }
        }

        private static bool RemoveAbandonedLease(string lease)
        {
            CheckLink(lease);
            string[] markers = Directory.GetFileSystemEntries(lease);
            if (markers.Length != 1) return false;
            string owner = Path.GetFileName(markers[0]);
            int dash = owner.IndexOf('-');
            if (dash < 1 || !int.TryParse(owner.Substring(0, dash), out int pid) || pid < 1
                || !Guid.TryParseExact(owner.Substring(dash + 1), "D", out _)) return false;
            CheckLink(markers[0]);
            try
            {
                using var process = Process.GetProcessById(pid);
                if (!process.HasExited) return false;
            }
            catch (ArgumentException) { Debug.WriteLine("Recovering an abandoned bundle update lock."); }
            RemoveLease(lease, owner);
            return true;
        }

        private static void RemoveLease(string lease, string owner)
        {
            string marker = Target(lease, owner);
            if (!File.Exists(marker)) return;
            File.Delete(marker);
            Directory.Delete(lease, false);
        }

        private sealed class Guard(string lease, string owner) : IDisposable
        {
            public void Dispose() { RemoveLease(lease, owner); }
        }

        internal static bool Idle(string root)
        {
            return !Exists(Target(root, Work)) && !Exists(Target(root, LockName))
                && !Exists(Target(root, ".client-update-work")) && !Exists(Target(root, ".client-update-python"));
        }

        private static bool Exists(string path) => File.Exists(path) || Directory.Exists(path);

        internal static string Start(string root)
        {
            string work = Target(root, Work);
            string candidate = Target(root, Work + "-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(candidate);
            try
            {
                File.WriteAllText(Path.Combine(candidate, "owner"), Owner);
                Directory.CreateDirectory(Path.Combine(candidate, "new"));
                Directory.Move(candidate, work);
            }
            finally
            {
                if (Directory.Exists(candidate)) Directory.Delete(candidate, true);
            }
            return Target(root, Work + "/new");
        }

        private static void WriteJson(string path, object value)
        {
            using var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            JsonSerializer.Serialize(output, value);
            output.Flush(true);
        }

        internal static void StageReceipt(string staging, Dictionary<string, string> files)
        {
            WriteJson(Target(staging, Receipt), files);
        }

        // Removing the pending journal commits the release. Until then each old
        // file stays in the transaction directory, including the previous receipt.
        internal static void Prepare(string root, IReadOnlyList<string> changes)
        {
            string journal = Target(root, Journal);
            var existed = new Dictionary<string, bool>();
            foreach (string rel in changes)
            {
                ValidateTransactionName(rel);
                string live = Target(root, rel);
                if (Directory.Exists(live)) throw new IOException("Asset target is a directory: " + rel);
                if (!File.Exists(Target(root, Work + "/new/" + rel)))
                    throw new IOException("Staged asset is missing: " + rel);
                bool prior = File.Exists(live);
                existed.Add(rel, prior);
                if (!prior) continue;
                string backup = Target(root, Work + "/old/" + rel);
                Directory.CreateDirectory(Path.GetDirectoryName(backup));
                File.Copy(live, backup);
            }
            string marker = Target(root, Work + "/prepared.json");
            WriteJson(marker, existed);
            File.Move(marker, journal);
        }

        internal static void Commit(string root, IReadOnlyList<string> changes)
        {
            Prepare(root, changes);
            try
            {
                foreach (string rel in changes)
                {
                    string live = Target(root, rel);
                    Directory.CreateDirectory(Path.GetDirectoryName(live));
                    File.Move(Target(root, Work + "/new/" + rel), live, File.Exists(Target(root, Work + "/old/" + rel)));
                }
                File.Delete(Target(root, Journal));
            }
            catch
            {
                Recover(root);
                throw;
            }
        }

        private static void ValidateTransactionName(string rel)
        {
            if (rel != Receipt && rel != Backup) ValidateAssetName(rel);
        }

        internal static void Recover(string root)
        {
            if (Exists(Target(root, ".client-update-work")))
                throw new IOException("The web updater has an unfinished release. Run it to recover the bundle.");
            if (Exists(Target(root, ".client-update-python")))
                throw new IOException("The Python updater has an unfinished release. Run it to recover the bundle.");
            if (!Exists(Target(root, Work))) return;
            VerifyOwner(root);
            string journal = Target(root, Journal);
            if (File.Exists(journal))
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(journal));
                var seen = new HashSet<string>(Portable);
                var entries = new List<(string Path, bool Existed)>();
                foreach (var member in doc.RootElement.EnumerateObject())
                {
                    ValidateTransactionName(member.Name);
                    if (!seen.Add(member.Name)) throw new InvalidDataException("Duplicate rollback path.");
                    bool prior = member.Value.GetBoolean();
                    if (prior && !File.Exists(Target(root, Work + "/old/" + member.Name)))
                        throw new IOException("Previous asset is missing from rollback: " + member.Name);
                    entries.Add((member.Name, prior));
                }
                // A candidate still in staging was never moved into the live bundle.
                // Keep the backups themselves intact until every restore has succeeded.
                foreach (var entry in Enumerable.Reverse(entries))
                {
                    if (File.Exists(Target(root, Work + "/new/" + entry.Path))) continue;
                    string live = Target(root, entry.Path);
                    if (entry.Existed)
                    {
                        string original = Target(root, Work + "/old/" + entry.Path);
                        string copy = Target(root, Work + "/restore.tmp");
                        File.Copy(original, copy, true);
                        File.Move(copy, live, true);
                    }
                    else File.Delete(live);
                }
                File.Delete(journal);
            }
            DiscardStaging(root);
        }

        private static void VerifyOwner(string root)
        {
            string file = Target(root, Work + "/owner");
            if (!File.Exists(file) || File.ReadAllText(file) != Owner)
                throw new IOException("Unrecognized bundle update directory; preserving its files.");
        }

        internal static void DiscardStaging(string root)
        {
            if (File.Exists(Target(root, Journal))) return; // Recovery still owns these backups.
            string work = Target(root, Work);
            if (!Directory.Exists(work)) return;
            VerifyOwner(root);
            // An exit during recursive cleanup must not leave a half-deleted
            // workspace at the recovery path.
            string discard = Target(root, Work + "-discard-" + Guid.NewGuid().ToString("N"));
            Directory.Move(work, discard);
            Directory.Delete(discard, true);
        }
    }
}
