package msjr.client;

import java.util.List;
import java.util.Set;
import msjr.api.ClientService;
import msjr.api.ModuleEntrypoint;

/** Base for modules that expose the bounded Minecraft 26.4 client service. */
public abstract class ClientModuleEntrypoint implements ModuleEntrypoint, ClientService {
  private final Minecraft264ClientService client = new Minecraft264ClientService();

  @Override public final Set<String> capabilities() { return client.capabilities(); }

  @Override
  public final Object request(String sessionId, String capability, List<Object> arguments)
      throws Exception {
    return client.request(sessionId, capability, arguments);
  }

  @Override public final void closeSession(String sessionId) { client.closeSession(sessionId); }
}
