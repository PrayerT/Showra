import { AppShell } from "./components";
import {
  CostsPage,
  ChannelsPage,
  ExceptionsPage,
  InquiriesPage,
  IntegrationsPage,
  InquiryDetail,
  JobsPage,
  LoginPage,
  ModelRunPage,
  NotFound,
  OverviewPage,
  AttributionPage,
  PageEditor,
  ProductReviewPage,
  ProductsPage,
  PublishedPage,
  RegistrationPage,
  SalesPagesPage,
  SettingsPage,
} from "./pages";
import { ApprovalsPage, OrdersPage } from "./transaction-ui";
import {
  OwnerBusinessPage,
  OwnerCatalogPage,
  OwnerHomePage,
  OwnerInsightsPage,
  OwnerInventoryPage,
} from "./owner-ui";
import {
  OwnerInquiryDetailPage,
  OwnerInquiryListPage,
  OwnerProductListPage,
} from "./owner-records";
import { OwnerProductWorkflowPage } from "./pages/owner-product-workflow";
import { BulkImageReviewPage } from "./pages/bulk-image-review";
import {
  OwnerCatalogDetailPage,
  OwnerCatalogListPage,
  OwnerCatalogWizardPage,
} from "./owner-catalog-workflow";
import { usePath } from "./router";
import { useEffect } from "react";
import { useShowra } from "./api";
import { canAccessSupplierPath } from "./permissions";

export function App() {
  const path = usePath();
  const { authenticated, booting, organization } = useShowra();
  useEffect(() => {
    if (!booting && !authenticated && path !== "/login" && path !== "/register") {
      window.history.replaceState({}, "", "/login");
      window.dispatchEvent(new PopStateEvent("popstate"));
    }
  }, [authenticated, booting, path]);
  if (booting)
    return (
      <div className="app-loading">
        <span />
        <p>正在加载 Showra 工作空间…</p>
      </div>
    );
  if (!authenticated && path !== "/login" && path !== "/register") return null;
  if (path === "/login") return <LoginPage />;
  if (path === "/register") return <RegistrationPage />;
  if (path.startsWith("/ops") && organization?.role !== "PLATFORM_OPERATOR")
    return (
      <AppShell path="/">
        <div className="route-stage">
          <NotFound />
        </div>
      </AppShell>
    );
  if (!path.startsWith("/ops") && !canAccessSupplierPath(organization?.role, path))
    return (
      <AppShell path="/">
        <div className="route-stage">
          <NotFound />
        </div>
      </AppShell>
    );
  let page;
  if (path === "/") page = organization?.role === "OWNER" ? <OwnerHomePage /> : <OverviewPage />;
  else if (path === "/business") page = <OwnerBusinessPage />;
  else if (path === "/catalog") page = <OwnerCatalogPage />;
  else if (path === "/inventory") page = <OwnerInventoryPage />;
  else if (path === "/insights") page = <OwnerInsightsPage />;
  else if (path === "/attribution") page = <AttributionPage />;
  else if (path === "/products")
    page = organization?.role === "OWNER" ? <OwnerProductListPage /> : <ProductsPage />;
  else if (path === "/products/image-review") page = <BulkImageReviewPage />;
  else if (/^\/products\/[\w-]+$/.test(path))
    page = organization?.role === "OWNER" ? <OwnerProductWorkflowPage /> : <ProductReviewPage />;
  else if (path === "/pages")
    page = organization?.role === "OWNER" ? <OwnerCatalogListPage /> : <SalesPagesPage />;
  else if (path === "/pages/new")
    page = organization?.role === "OWNER" ? <OwnerCatalogWizardPage /> : <PageEditor />;
  else if (/^\/pages\/[\w-]+\/edit$/.test(path))
    page = organization?.role === "OWNER" ? <OwnerCatalogWizardPage /> : <NotFound />;
  else if (/^\/pages\/[\w-]+$/.test(path))
    page = organization?.role === "OWNER" ? <OwnerCatalogDetailPage /> : <PublishedPage />;
  else if (path === "/inquiries")
    page = organization?.role === "OWNER" ? <OwnerInquiryListPage /> : <InquiriesPage />;
  else if (/^\/inquiries\/[\w-]+$/.test(path))
    page = organization?.role === "OWNER" ? <OwnerInquiryDetailPage /> : <InquiryDetail />;
  else if (path === "/approvals") page = <ApprovalsPage />;
  else if (path === "/orders") page = <OrdersPage />;
  else if (/^\/orders\/[\w-]+$/.test(path)) page = <OrdersPage orderId={path.split("/").pop()} />;
  else if (path === "/jobs") page = <JobsPage />;
  else if (path === "/integrations") page = <IntegrationsPage />;
  else if (path === "/channels") page = <ChannelsPage />;
  else if (path === "/settings") page = <SettingsPage />;
  else if (path === "/ops/exceptions") page = <ExceptionsPage />;
  else if (/^\/ops\/runs\/[\w-]+$/.test(path)) page = <ModelRunPage />;
  else if (path === "/ops/costs") page = <CostsPage />;
  else page = <NotFound />;
  return (
    <AppShell path={path}>
      <div className="route-stage" key={path}>
        {page}
      </div>
    </AppShell>
  );
}
