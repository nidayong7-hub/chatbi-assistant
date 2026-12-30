import { redirect } from "next/navigation";

export default function GovernanceRedirectPage() {
  redirect("/users?tab=audit");
}
