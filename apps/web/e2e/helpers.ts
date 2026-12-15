import type { Page } from "@playwright/test";

/**
 * Crea una cuenta y una organización por el API, desde el mismo navegador:
 * la cookie de refresh queda en la página y la app entra sola. Así cada
 * prueba arranca limpia sin pasar por el formulario de registro.
 */
export async function signUp(page: Page, orgName = "Colegio E2E") {
  const email = `e2e-${Date.now()}-${Math.random().toString(36).slice(2, 8)}@test.echo`;
  const register = await page.request.post("/api/auth/register", {
    data: { email, password: "supersegura123", name: "Directora Prueba" },
  });
  if (!register.ok()) throw new Error(`registro: ${register.status()} ${await register.text()}`);
  const { access_token: token } = await register.json();
  const org = await page.request.post("/api/auth/organizations", {
    data: { name: orgName },
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!org.ok()) throw new Error(`organización: ${org.status()} ${await org.text()}`);
  const { id: orgId } = await org.json();
  const headers = { Authorization: `Bearer ${token}`, "X-Organization-Id": orgId };
  // La ventana de "Mi voz" sale al entrar; "Más tarde" la frena un día.
  await page.request.post("/api/me/voice/prompt-seen", { headers: { Authorization: `Bearer ${token}` } });
  // Al registrarse también se crea la cuenta individual: se entra a la organización.
  await page.addInitScript((id) => localStorage.setItem("echo_org", id), orgId);
  return { email, token, orgId, headers };
}
