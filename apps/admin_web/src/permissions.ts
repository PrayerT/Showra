export const productEditors = ["OWNER", "ADMIN", "EDITOR"];
export const salesManagers = ["OWNER", "ADMIN", "SALES"];
export const organizationAdmins = ["OWNER", "ADMIN"];

export function canEditProducts(role?: string) {
  return productEditors.includes(role || "");
}

export function canManageSales(role?: string) {
  return salesManagers.includes(role || "");
}

export function canAdministerOrganization(role?: string) {
  return organizationAdmins.includes(role || "");
}

export function isReadOnly(role?: string) {
  return role === "VIEWER";
}

export function canAccessSupplierPath(role: string | undefined, path: string) {
  if (!role) return false;
  if (role === "OWNER" || role === "ADMIN") return true;
  if (role === "VIEWER")
    return (
      path === "/" ||
      path.startsWith("/products") ||
      path === "/pages" ||
      (path !== "/pages/new" && /^\/pages\/[\w-]+$/.test(path)) ||
      path.startsWith("/jobs")
    );
  if (role === "SALES")
    return (
      path === "/" ||
      path.startsWith("/pages") ||
      path.startsWith("/inquiries") ||
      path.startsWith("/orders")
    );
  if (role === "EDITOR")
    return (
      path === "/" ||
      path.startsWith("/products") ||
      path.startsWith("/jobs") ||
      path.startsWith("/channels")
    );
  return false;
}
