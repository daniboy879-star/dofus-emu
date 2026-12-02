using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Configuration;

namespace DofusFarm
{
    /// <summary>Cross-platform key/value config store backed by a JSON file.</summary>
    ///
    /// Replaces Windows registry reads/writes so the same code path runs on
    /// Windows and Linux without #if blocks. Values are persisted to
    /// <see cref="ConfigPath"/> (next to the executable) and cached in memory.
    public sealed class AppConfig
    {
        private static readonly string ConfigPath =
            Path.Combine(AppContext.BaseDirectory, "farm-config.json");

        private static readonly Lazy<AppConfig> _instance = new(() => new AppConfig());
        public static AppConfig Current => _instance.Value;

        private readonly Dictionary<string, string> _values =
            new(StringComparer.OrdinalIgnoreCase);

        private AppConfig()
        {
            if (File.Exists(ConfigPath))
            {
                try
                {
                    foreach (var kv in JsonSerializer.Deserialize<Dictionary<string, string>>(
                             File.ReadAllText(ConfigPath),
                             new JsonSerializerOptions { PropertyNameCaseInsensitive = true }))
                    {
                        if (kv.Key != null) _values[kv.Key] = kv.Value;
                    }
                }
                catch (Exception ex) { Debug.WriteLine("[WARN] AppConfig load: " + ex.Message); }
            }
        }

        /// <summary>Read a value. Returns <paramref name="defaultValue"/> when missing.</summary>
        public string Get(string key, string defaultValue = null)
        {
            return _values.TryGetValue(key, out var v) ? v : defaultValue;
        }

        /// <summary>Read a value as an integer. Returns <paramref name="defaultValue"/> when missing or unparseable.</summary>
        public int GetInt(string key, int defaultValue = 0)
        {
            var v = Get(key);
            return v != null && int.TryParse(v, out int n) ? n : defaultValue;
        }

        /// <summary>Write a value. Persisted to disk immediately.</summary>
        public void Set(string key, string value)
        {
            _values[key] = value;
            try
            {
                var json = JsonSerializer.Serialize(_values,
                    new JsonSerializerOptions { WriteIndented = true });
                File.WriteAllText(ConfigPath, json);
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] AppConfig save: " + ex.Message); }
        }
    }
}
