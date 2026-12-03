using System;

namespace DofusFarm.Engine
{
    public class InstanceModel {
        public string Name { get; set; } public string CustomName { get; set; } public string DisplayName { get; set; }
        public int Port { get; set; } public int RamMb { get; set; } public int Cores { get; set; } public int Pid { get; set; }
        private string _serial;
        public string Serial {
            get {
                if (!string.IsNullOrEmpty(_serial)) return _serial;
                if (!string.IsNullOrEmpty(PhoneModelId)) {
                    var prof = DeviceCatalog.GetProfile(PhoneModelId);
                    if (prof != null && !string.IsNullOrEmpty(prof.SerialPrefix)) {
                        return prof.SerialPrefix + (10000000 + Port).ToString();
                    }
                }
                return "emulator-" + Port;
            }
            set { _serial = value; }
        }
        public bool IsRunning { get; set; } public bool IsWarmReady { get; set; }
        public string Proxy { get; set; } public string PhoneModelId { get; set; } public string PhoneModelName { get; set; }
    }
}
