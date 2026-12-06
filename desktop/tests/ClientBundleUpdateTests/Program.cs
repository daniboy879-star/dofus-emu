using System.Net;
using System.Text;
using System.Text.Json;
using DofusFarm.Engine;

internal static class Program
{
    const string Script = "build/script.js", Css = "build/styles-native.css", Icon = "assets/ui/menu.svg";
    const string ScriptV = "Js4R7nPk", CssV = "Cx8v2Qsm", IconV = "Ui9z6Kwb";
    static readonly string root = Directory.CreateTempSubdirectory("bundle-update-tests-").FullName;
    static readonly string bundle = Path.Combine(root, "client", "www");
    static readonly string origin = Path.Combine(root, "origin");
    static readonly List<string> logs = new();
    static readonly List<string> requests = new();
    static int failures;
    static string fixture;
    static Action<string> onRequest;
    static int published;

    static void Write(string dir, string name, string data)
    {
        string path = Path.Combine(dir, name);
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        File.WriteAllText(path, data);
    }

    static string Read(string name) => File.ReadAllText(Path.Combine(bundle, name));
    static string Page(char ch) => new string(ch, (int)ClientBundle.MinScriptBytes + 32);
    static void Receipt(params (string, string)[] versions)
        => Write(bundle, "client_version.json", JsonSerializer.Serialize(versions.ToDictionary(v => v.Item1, v => v.Item2)));
    static bool CheckUpdate(out string current, out string latest)
        => ClientBundle.CheckForCdnUpdate(0, out current, out latest, logs.Add);
    static int Install() => ClientBundle.EnsureUpToDate(0, logs.Add);

    static void Reset()
    {
        foreach (string dir in new[] { bundle, origin })
        {
            if (Directory.Exists(dir)) Directory.Delete(dir, true);
            Directory.CreateDirectory(dir);
        }
        Write(bundle, "index.html", "<html></html>");
        Write(bundle, Script, Page('a'));
        Write(bundle, Css, new string('a', 300));
        Receipt((Script, ScriptV), (Css, "OldCss45"));
        Write(origin, "manifest.json", fixture);
        Write(origin, Script, Page('b'));
        Write(origin, Css, new string('b', 300));
        Write(origin, Icon, "<svg></svg>");
        logs.Clear();
        requests.Clear();
        onRequest = null;
        published = 0;
    }

    static void Test(string name, Action run)
    {
        try { Reset(); run(); Console.WriteLine("PASS " + name); }
        catch (Exception ex) { failures++; Console.Error.WriteLine("FAIL " + name + ": " + ex.Message); }
    }

    static void Expect(bool condition, string reason)
    {
        if (!condition) throw new InvalidOperationException(reason + " | " + string.Join(" | ", logs));
    }

    // Register only this in-process fixture origin. The normal updater still uses its real
    // WebClient, URL construction, manifest comparison, download and filesystem code.
    sealed class FixtureOrigin : IWebRequestCreate
    {
        public WebRequest Create(Uri uri) => new AssetRequest(uri);
    }
    sealed class AssetRequest(Uri uri) : WebRequest
    {
        public override Uri RequestUri => uri;
        public override int Timeout { get; set; }
        public override IWebProxy Proxy { get; set; }
        public override ICredentials Credentials { get; set; }
        public override string Method { get; set; }
        public override WebHeaderCollection Headers { get; set; } = new();
        public override WebResponse GetResponse()
        {
            string rel = uri.AbsolutePath.TrimStart('/');
            requests.Add(rel);
            onRequest?.Invoke(rel);
            string path = Path.Combine(origin, rel);
            if (!File.Exists(path)) throw new WebException("Fixture asset unavailable");
            return new AssetResponse(uri, File.ReadAllBytes(path));
        }
        public override void Abort() { }
    }
    sealed class AssetResponse(Uri uri, byte[] bytes) : WebResponse
    {
        public override Uri ResponseUri => uri;
        public override long ContentLength => bytes.Length;
        public override WebHeaderCollection Headers { get; } = new();
        public override Stream GetResponseStream() => new MemoryStream(bytes);
    }

    static int Main()
    {
        try
        {
            File.WriteAllText(Path.Combine(root, "network.ini"), "login_host=fixture.invalid\n");
            Environment.SetEnvironmentVariable("DOFUS_RIG_ROOT", root);
            Environment.SetEnvironmentVariable("DOFUS_APP_DATA_ROOT", Path.Combine(root, "appdata"));
            Directory.SetCurrentDirectory(root);
            if (!WebRequest.RegisterPrefix("https://fixture.invalid/", new FixtureOrigin()))
                throw new InvalidOperationException("Fixture origin registration failed");
            NetworkSettings.For().LoginHost = "fixture.invalid";
            ClientBundle.OnBundleUpdated += _ => published++;
            fixture = File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "updater-release.json"));

            Test("shared manifest detects a CSS-only version bump and new nested asset", () =>
            {
                Expect(ClientBundle.BundleDir() == bundle, "test root resolution");
                Expect(CheckUpdate(out _, out var latest) && latest != "", "check reported no update");
                Expect(Install() == 2, "expected two adopted assets");
                Expect(!requests.Contains(Script), "unchanged script was fetched");
                Expect(Read(Script) == Page('a') && Read(Css) == new string('b', 300) && Read(Icon) == "<svg></svg>", "wrong live bytes");
                Expect(!CheckUpdate(out var current, out var stable) && current == ScriptV && stable == ScriptV
                    && Install() == 0 && published == 1, "second update was not idempotent");
            });
            Test("missing nested asset is repaired despite a matching legacy receipt", () =>
            {
                Receipt((Script, ScriptV), (Css, CssV), (Icon, IconV));
                Expect(CheckUpdate(out _, out _), "missing file was reported current");
                Expect(Install() == 1 && Read(Icon) == "<svg></svg>", "missing file was not restored");
                Expect(!requests.Contains(Script) && !requests.Contains(Css), "unchanged file was fetched");
            });
            Test("one failed download keeps prior files and receipt until a complete retry", () =>
            {
                string oldStamp = Read("client_version.json");
                string oldScript = Read(Script), oldCss = Read(Css);
                Write(origin, "manifest.json", """{"files":[{"filename":"build/script.js","version":"new-js"},{"filename":"build/styles-native.css","version":"new-css"}]}""");
                File.Delete(Path.Combine(origin, Css));
                Expect(Install() == 0 && published == 0, "an incomplete release reported success");
                Expect(Read(Script) == oldScript && Read(Css) == oldCss && Read("client_version.json") == oldStamp, "an incomplete release changed the live bundle");
                Write(origin, Css, new string('c', 300));
                Expect(CheckUpdate(out _, out _) && Install() == 2 && Read(Css) == new string('c', 300), "retry did not install both files");
            });
            Test("retired entries are removed from the receipt while their files remain", () =>
            {
                Receipt((Script, ScriptV), (Css, CssV), (Icon, IconV), ("unused/data.bin", "old"));
                Write(bundle, Icon, "<svg></svg>");
                Write(bundle, "unused/data.bin", "previous file");
                Expect(CheckUpdate(out _, out _), "obsolete receipt was reported current");
                Expect(Install() == 0 && published == 0, "receipt-only reconciliation counted an asset");
                Expect(Read("unused/data.bin") == "previous file" && !Read("client_version.json").Contains("unused/data.bin")
                    && !CheckUpdate(out _, out _), "retired asset or receipt was mishandled");
            });
            Test("string maps, keyed records and escaped opaque receipt values round-trip", () =>
            {
                const string token = "new-\"style\\02";
                Write(origin, "manifest.json", JsonSerializer.Serialize(new
                {
                    files = new Dictionary<string, object>
                    {
                        [Script] = ScriptV,
                        ["style"] = new { version = token, filename = Css },
                        [Icon] = new { version = IconV }
                    }
                }));
                Expect(Install() == 2, "mapping format did not install");
                using var receipt = JsonDocument.Parse(Read("client_version.json"));
                Expect(receipt.RootElement.GetProperty(Css).GetString() == token, "receipt token did not round-trip");
                Expect(!CheckUpdate(out _, out _), "a current mapping was reported stale");
            });
            Test("zero-byte and HTML error replacements keep the complete release pending", () =>
            {
                Receipt((Script, ScriptV), (Css, CssV), (Icon, IconV));
                Write(bundle, Icon, "");
                Expect(CheckUpdate(out _, out _), "zero-byte local asset was reported current");
                Write(origin, Icon, "<!doctype html><html>Error</html>");
                Expect(Install() == 0 && Read(Icon) == "" && published == 0, "HTML error body was adopted");
                Write(origin, Icon, "<svg></svg>");
                Expect(Install() == 1 && Read(Icon) == "<svg></svg>", "valid SVG did not repair the file");
            });
            Test("invalid manifests are distinguished from current and make no writes", () =>
            {
                string old = Read("client_version.json");
                foreach (string json in new[]
                {
                    "{", "{}", """{"files":{}}""", """{"files":{"new.css":null}}""",
                    """{"files":[{"version":"v"}]}""", """{"files":{"new.css":{"filename":null,"version":"v"}}}""",
                    """{"files":{"new.css":"   "}}""", """{"files":{"file.css":"x","FILE.css":"y"}}""",
                    """{"files":{"file.css":"x","file.css":"y"}}""",
                    """{"files":{"file.css":{"version":"x","version":"y"}}}""",
                    """{"files":[],"files":{"valid.css":"v"}}""", """{"files":{"dir":"v","dir/file":"v"}}"""
                })
                {
                    Write(origin, "manifest.json", json);
                    logs.Clear();
                    Expect(!CheckUpdate(out _, out var latest) && latest == "" &&
                        logs.Any(v => v.Contains("Invalid remote manifest")), "invalid check was reported current");
                    Expect(Install() == 0 && Read("client_version.json") == old && published == 0,
                        "invalid input modified live state");
                }
            });
            Test("remote paths stay inside the bundle and leave host metadata alone", () =>
            {
                string outside = Path.Combine(root, "client", "outside");
                File.WriteAllText(outside, "user file");
                foreach (string name in new[] { "../outside", "/absolute", "a/../../outside", "a\\..\\outside",
                         "assets/%2e%2e/outside", "styles.css?theme=x", "C:asset", "aux.txt",
                         "a//b", "assets/trailing.", "client_version.json", "build/script.js.bak",
                         ".client-update-lock/owner", ".client-bundle-update/new", "standalone.html" })
                {
                    Write(origin, "manifest.json", JsonSerializer.Serialize(new { files = new Dictionary<string, string> { [name] = "v" } }));
                    Expect(!CheckUpdate(out _, out var latest) && latest == "" && Install() == 0,
                        "unsafe or reserved name was accepted: " + name);
                }
                Expect(File.ReadAllText(outside) == "user file" && !requests.Any(r => r != "manifest.json"),
                    "unsafe asset was fetched or written");
            });
            Test("linked directory does not redirect live writes outside the bundle", () =>
            {
                string outside = Path.Combine(root, "outside-assets");
                Directory.CreateDirectory(outside);
                Write(outside, "ui/menu.svg", "user file");
                string link = Path.Combine(bundle, "assets");
                try { Directory.CreateSymbolicLink(link, outside); }
                catch (UnauthorizedAccessException) when (OperatingSystem.IsWindows())
                {
                    Console.WriteLine("  directory symlinks require Developer Mode or create-link permission on this Windows account");
                    return;
                }
                try
                {
                    Expect(!CheckUpdate(out _, out var latest) && latest == "" && Install() == 0 &&
                        File.ReadAllText(Path.Combine(outside, "ui/menu.svg")) == "user file", "symlink escaped");
                }
                finally { Directory.Delete(link); }
            });
            Test("release changes during downloads are retried with a coherent manifest", () =>
            {
                string old = Read("client_version.json");
                onRequest = rel =>
                {
                    if (rel == Icon) Write(origin, "manifest.json", fixture.Replace(IconV, "next-icon"));
                };
                Expect(Install() == 0 && Read("client_version.json") == old && Read(Css) == new string('a', 300)
                    && !File.Exists(Path.Combine(bundle, Icon)) && published == 0, "rollover mixed releases");
                onRequest = null;
                Expect(Install() == 2 && !CheckUpdate(out _, out _), "next release retry failed");
            });
            Test("a failed file replacement rolls back earlier files and the receipt", () =>
            {
                string oldReceipt = Read("client_version.json");
                int manifests = 0;
                onRequest = rel =>
                {
                    // After the downloads, an unrelated file now occupies the
                    // directory needed by the second asset. The first move can
                    // succeed, then the real filesystem will refuse the second.
                    if (rel == "manifest.json" && ++manifests == 2)
                        Write(bundle, "assets/ui", "unrelated file");
                };
                Expect(Install() == 0 && published == 0 && manifests == 2, "failed replacement reported success");
                Expect(Read(Css) == new string('a', 300) && Read("assets/ui") == "unrelated file"
                    && Read("client_version.json") == oldReceipt, "failed commit left a mixed release");
                File.Delete(Path.Combine(bundle, "assets/ui"));
                onRequest = null;
                Expect(Install() == 2 && !CheckUpdate(out _, out _), "commit failure could not retry");
            });
            Test("launch recovers a transaction interrupted after files and receipt moved", () =>
            {
                string oldReceipt = Read("client_version.json");
                string staging = BundleRelease.Start(bundle);
                Write(staging, Css, "partial css");
                Write(staging, Icon, "partial icon");
                BundleRelease.StageReceipt(staging, BundleRelease.ParseManifest(fixture));
                string[] changed = { Css, Icon, BundleRelease.Receipt };
                BundleRelease.Prepare(bundle, changed);
                // The previous process stopped after moving candidates but before
                // clearing its durable commit marker. Use the actual journal writer.
                foreach (string path in changed)
                {
                    string dest = Path.Combine(bundle, path);
                    Directory.CreateDirectory(Path.GetDirectoryName(dest));
                    File.Move(Path.Combine(staging, path), dest, true);
                }
                Write(bundle, ".client-update-lock/2147483646-579c2aed-6527-4482-98e5-d469f617caf9", "");
                Expect(ClientBundle.SelfHeal(bundle, logs.Add), "launch did not recover the interrupted bundle");
                Expect(Read(Css) == new string('a', 300) && !File.Exists(Path.Combine(bundle, Icon))
                    && Read("client_version.json") == oldReceipt, "launch recovery left mixed files or receipt");
                Expect(Install() == 2 && !CheckUpdate(out _, out _), "recovered release did not retry");
            });
            Test("an existing unowned working directory keeps all of its contents", () =>
            {
                const string path = ".client-bundle-update/user-notes";
                Write(bundle, path, "personal file");
                Expect(!CheckUpdate(out _, out var latest) && latest == "" && Install() == 0
                    && Read(path) == "personal file", "foreign working directory was deleted or adopted");
            });
            Test("read-only bundles can still launch and report pending versions", () =>
                {
                    if (OperatingSystem.IsWindows()) return; // Windows ACLs require separate administrator setup.
                    var mode = File.GetUnixFileMode(bundle);
                    try
                    {
                        File.SetUnixFileMode(bundle, UnixFileMode.UserRead | UnixFileMode.UserExecute);
                        Expect(ClientBundle.SelfHeal(bundle, logs.Add) && CheckUpdate(out _, out _),
                            "read-only install could not inspect its working files");
                    }
                    finally { File.SetUnixFileMode(bundle, mode); }
                });
            Test("a live writer or another updater's unfinished transaction defers the release", () =>
            {
                string old = Read("client_version.json");
                foreach (string marker in new[] { ".client-update-lock/" + Environment.ProcessId + "-" + Guid.NewGuid(),
                         ".client-update-work/in-progress", ".client-update-python/in-progress" })
                {
                    Write(bundle, marker, "");
                    Expect(!CheckUpdate(out _, out var latest) && latest == "" && Install() == 0
                        && Read("client_version.json") == old && File.Exists(Path.Combine(bundle, marker)),
                        "another updater's lease or journal was touched");
                    Directory.Delete(Path.GetDirectoryName(Path.Combine(bundle, marker)), true);
                }
                Expect(Install() == 2, "release could not resume");
            });
            return failures == 0 ? 0 : 1;
        }
        finally
        {
            Directory.SetCurrentDirectory(Path.GetTempPath());
            Directory.Delete(root, true);
        }
    }
}
