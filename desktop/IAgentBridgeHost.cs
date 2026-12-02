using System.Collections.Generic;
using System.Threading.Tasks;

namespace DofusFarm.Engine
{
    /// <summary>
    /// Minimal surface AgentDirectiveBridge needs to target and execute scripts on
    /// client instances. Implemented by WebView2Backend (Windows) and Linux backends.
    /// </summary>
    public interface IAgentBridgeHost
    {
        ICollection<string> GetActiveInstanceIds();
        Task<string> ExecuteAgentScriptAsync(string instanceId, string script, int timeoutMs);
    }
}
