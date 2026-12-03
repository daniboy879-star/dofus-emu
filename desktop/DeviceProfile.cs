using System;
using System.Collections.Generic;
using System.Linq;

namespace DofusFarm.Engine
{
    public class DeviceProfile {
        public string Id { get; set; } public string DisplayName { get; set; } public string Brand { get; set; } public string Manufacturer { get; set; }
        public string Model { get; set; } public string ProductName { get; set; } public string ProductDevice { get; set; } public string Board { get; set; }
        public string Hardware { get; set; } public string Platform { get; set; } public string SocManufacturer { get; set; } public string SocModel { get; set; }
        public string BuildId { get; set; } public string BuildFingerprint { get; set; } public string GlVendor { get; set; } public string GlRenderer { get; set; }
        public int LcdWidth { get; set; } public int LcdHeight { get; set; } public int LcdDensity { get; set; } public int MaxTextureSize { get; set; }
        public string UserAgent { get; set; } public string SerialPrefix { get; set; }
    }

    public static class DeviceCatalog {
        private static string BuildUa(string model, string build, bool mobile = true) {
            string chromeVer = Environment.GetEnvironmentVariable("DOFUS_CHROME_UA_VERSION");
            if (string.IsNullOrEmpty(chromeVer)) chromeVer = Environment.GetEnvironmentVariable("DOFUS_DEFAULT_CHROME_UA") ?? "Chrome/120.0.0.0";
            return string.Format("Mozilla/5.0 (Linux; Android 10; {0} Build/{1}) AppleWebKit/537.36 (KHTML, like Gecko) {2} {3}Safari/537.36",
                model, build, chromeVer, mobile ? "Mobile " : "");
        }

        private static DeviceProfile Make(
            string id, string display, string brand, string manuf, string model,
            string prodName, string prodDev, string board, string hw, string plat,
            string socManuf, string socModel, string buildId, string fp,
            int w, int h, int dpi, string glVendor, string glRenderer, int maxTex,
            string ua, string prefix) {
            return new DeviceProfile {
                Id = id, DisplayName = display, Brand = brand, Manufacturer = manuf, Model = model,
                ProductName = prodName, ProductDevice = prodDev, Board = board, Hardware = hw, Platform = plat,
                SocManufacturer = socManuf, SocModel = socModel, BuildId = buildId, BuildFingerprint = fp,
                LcdWidth = w, LcdHeight = h, LcdDensity = dpi, GlVendor = glVendor, GlRenderer = glRenderer,
                MaxTextureSize = maxTex, UserAgent = ua, SerialPrefix = prefix
            };
        }

        private static readonly List<DeviceProfile> _profiles = new List<DeviceProfile> {
            Make("galaxy-a51", "Samsung Galaxy A51", "samsung", "samsung", "SM-A515F", "a51nsxx", "a51", "exynos9611", "exynos9611", "exynos9611", "Samsung", "Exynos 9611", "QP1A.190711.020.A515FXXU1ATA7", "samsung/a51nsxx/a51:10/QP1A.190711.020/A515FXXU1ATA7:user/release-keys", 1280, 720, 240, "ARM", "Mali-G72 MP3", 8192, BuildUa("SM-A515F", "QP1A.190711.020"), "R58M"),
            Make("galaxy-s10", "Samsung Galaxy S10", "samsung", "samsung", "SM-G973F", "beyond1lte", "beyond1", "exynos9820", "exynos9820", "exynos9820", "Samsung", "Exynos 9820", "QP1A.190711.020.G973FXXS4BTB3", "samsung/beyond1lte/beyond1:10/QP1A.190711.020/G973FXXS4BTB3:user/release-keys", 1280, 720, 240, "ARM", "Mali-G76 MP12", 8192, BuildUa("SM-G973F", "QP1A.190711.020"), "RZ8M"),
            Make("galaxy-s20", "Samsung Galaxy S20", "samsung", "samsung", "SM-G980F", "hubblenadx", "hubble", "exynos990", "exynos990", "exynos990", "Samsung", "Exynos 990", "QP1A.190711.020.G980FXXU1ATCT", "samsung/hubblenadx/hubble:10/QP1A.190711.020/G980FXXU1ATCT:user/release-keys", 1280, 720, 240, "ARM", "Mali-G77 MP11", 8192, BuildUa("SM-G980F", "QP1A.190711.020"), "RF8M"),
            Make("oneplus-8", "OnePlus 8", "OnePlus", "OnePlus", "IN2013", "OnePlus8_EEA", "OnePlus8", "kona", "qcom", "kona", "Qualcomm", "Snapdragon 865", "QKQ1.200114.002", "OnePlus/OnePlus8_EEA/OnePlus8:10/QKQ1.200114.002/2004111400:user/release-keys", 1280, 720, 240, "Qualcomm", "Adreno (TM) 650", 16384, BuildUa("IN2013", "QKQ1.200114.002"), "1F7E"),
            Make("poco-x3", "Xiaomi POCO X3 NFC", "POCO", "Xiaomi", "M2007J20CG", "surya_eea", "surya", "surya", "qcom", "sm7150", "Qualcomm", "Snapdragon 732G", "QKQ1.200512.002", "POCO/surya_eea/surya:10/QKQ1.200512.002/V12.0.4.0.QJGEUXM:user/release-keys", 1280, 720, 240, "Qualcomm", "Adreno (TM) 618", 16384, BuildUa("M2007J20CG", "QKQ1.200512.002"), "9B4C"),
            Make("redmi-note-9-pro", "Xiaomi Redmi Note 9 Pro", "Redmi", "Xiaomi", "Redmi Note 9 Pro", "joyeuse_eea", "joyeuse", "atoll", "qcom", "atoll", "Qualcomm", "Snapdragon 720G", "QKQ1.191215.002", "Redmi/joyeuse_eea/joyeuse:10/QKQ1.191215.002/V11.0.4.0.QJZEUXM:user/release-keys", 1280, 720, 240, "Qualcomm", "Adreno (TM) 618", 16384, BuildUa("Redmi Note 9 Pro", "QKQ1.191215.002"), "8F1B"),
            Make("galaxy-tab-s6", "Samsung Galaxy Tab S6 (16:9 Farm HD)", "samsung", "samsung", "SM-T860", "gts6lwifixx", "gts6l", "msmnile", "qcom", "msmnile", "Qualcomm", "Snapdragon 855", "QP1A.190711.020.T860XXU1BTJ2", "samsung/gts6lwifixx/gts6l:10/QP1A.190711.020/T860XXU1BTJ2:user/release-keys", 1280, 720, 240, "Qualcomm", "Adreno (TM) 640", 16384, BuildUa("SM-T860", "QP1A.190711.020", false), "R52M"),
            Make("galaxy-tab-a", "Samsung Galaxy Tab A (4:3 Tablet Mode)", "samsung", "samsung", "SM-T510", "gta3xlwifixx", "gta3xlwifi", "universal7904", "samsungexynos7904", "exynos5", "Samsung", "Exynos 7904", "QP1A.190711.020.T510XXU3BTE1", "samsung/gta3xlwifixx/gta3xlwifi:10/QP1A.190711.020/T510XXU3BTE1:user/release-keys", 1024, 768, 213, "ARM", "Mali-G71 MP2", 8192, BuildUa("SM-T510", "QP1A.190711.020", false), "R52N"),
            Make("webgl-minimal", "WebGL Minimal (Chrome Dofus)", "generic", "generic", "WebGLMinimal", "webgl_minimal", "webgl_minimal", "ranchu", "ranchu", "ranchu", "Google", "virgl", "QSR1.210820.001", "generic/webgl_minimal/webgl_minimal:10/QSR1.210820.001/7663313:userdebug/test-keys", 1280, 720, 240, "Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce GTX 1060 Direct3D11 vs_5_0 ps_5_0)", 16384, BuildUa("WebGLMinimal", "QSR1.210820.001"), "WGLM")
        };

        private static readonly Dictionary<string, DeviceProfile> _byId = _profiles.ToDictionary(p => p.Id, StringComparer.OrdinalIgnoreCase);

        public static List<DeviceProfile> GetAllProfiles() { return _profiles.ToList(); }
        public static DeviceProfile GetProfile(string id) { DeviceProfile p; return (!string.IsNullOrEmpty(id) && _byId.TryGetValue(id, out p)) ? p : _profiles[0]; }
        public static DeviceProfile GetDefaultProfileForIndex(int slotIndex) { return _profiles[Math.Max(0, slotIndex - 1) % _profiles.Count]; }
    }
}
