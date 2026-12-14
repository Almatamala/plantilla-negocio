import { Storefront } from "@/components/storefront";
import { initialProducts } from "@/lib/demo-defaults";

export default function Home() {
  return <Storefront products={initialProducts} />;
}
