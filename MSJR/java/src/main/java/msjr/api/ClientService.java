package msjr.api;

import java.util.List;
import java.util.Set;

/** Optional client adapter seam. Implementations must enforce Minecraft thread affinity. */
public interface ClientService {
  Set<String> capabilities();
  Object request(String sessionId, String capability, List<Object> arguments) throws Exception;
  void closeSession(String sessionId) throws Exception;
}
