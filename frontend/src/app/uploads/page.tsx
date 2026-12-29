import { redirect } from "next/navigation";

export default function UploadsRedirectPage() {
  redirect("/datasources?tab=files");
}
