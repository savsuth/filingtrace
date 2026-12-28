import { PageHeader, Panel, TextLink } from "@/components/page";

export default function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" />
      <Panel>
        <p>
          Nothing is stored under this address. <TextLink href="/">Go to the overview</TextLink>
        </p>
      </Panel>
    </>
  );
}
