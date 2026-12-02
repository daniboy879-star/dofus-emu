#if LINUX
using System;
using System.Collections.Generic;
using System.Linq;

namespace DofusFarm.Engine
{
    public class DeviceProfile
    {
        public string Id { get; set; }
        public string DisplayName { get; set; }
        public string Brand { get; set; }
        public string Manufacturer { get; set; }
        public string Model { get; set; }
        public string ProductName { get; set; }
        public string ProductDevice { get; set; }
        public string Board { get; set; }
        public string Hardware { get; set; }
        public string Platform { get; set; }
        public string SocManufacturer { get; set; }
        public string SocModel { get; set; }
        public string BuildId { get; set; }
        public string BuildFingerprint { get; set; }
        public string GlVendor { get; set; }
        public string GlRenderer { get; set; }
        public int LcdWidth { get; set; }
        public int LcdHeight { get; set; }
        public int LcdDensity { get; set; }
        public int MaxTextureSize { get; set; }
        public string UserAgent { get; set; }
        public string SerialPrefix { get; set; }
    }

    public static class DeviceCatalog
    {
        private static readonly List<DeviceProfile> _profiles = new List<DeviceProfile>
        {
            new DeviceProfile { Id = "linux-webview", DisplayName = "Linux WebView", Brand = "Linux", Manufacturer = "Linux", Model = "WebKitGTK", LcdWidth = 1280, LcdHeight = 720, LcdDensity = 240, SerialPrefix = "LNX" }
        };

        public static List<DeviceProfile> GetAllProfiles() { return _profiles.ToList(); }
        public static DeviceProfile GetProfile(string id) { return _profiles[0]; }
        public static DeviceProfile GetDefaultProfileForIndex(int slotIndex) { return _profiles[0]; }
    }
}
#endif
