/// <reference types="vite/client" />

declare const __AIOPS_API_BASE_URL__: string;

declare module "*.vue" {
  import type { DefineComponent } from "vue";

  const component: DefineComponent<object, object, unknown>;
  export default component;
}
