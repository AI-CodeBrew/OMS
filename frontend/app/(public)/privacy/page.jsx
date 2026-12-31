import Link from "next/link";
import BrandLogo from "../../../components/shared/BrandLogo";
import "../../landing.css";

// Public privacy policy (no login). Every statement here must stay true of
// what OMS really does: when a new kind of data or a new outside service is
// added, add it here too and move UPDATED forward.

const UPDATED = "31 December 2026";
const EMAIL = "fynktech@gmail.com";

export const metadata = {
  title: "Privacy Policy | FynkTech OMS",
  description:
    "How FynkTech OMS collects, uses, shares, protects and deletes information about merchants, their teams and their customers.",
};

function Mail({ subject }) {
  return (
    <a
      href={`mailto:${EMAIL}${subject ? `?subject=${encodeURIComponent(subject)}` : ""}`}
      className="font-medium !text-blue-700 underline underline-offset-2"
    >
      {EMAIL}
    </a>
  );
}

function List({ items }) {
  return (
    <ul className="list-disc space-y-2 pl-5 marker:text-slate-400">
      {items.map(([lead, text]) => (
        <li key={lead}>
          <strong className="font-semibold text-slate-900">{lead}:</strong> {text}
        </li>
      ))}
    </ul>
  );
}

const SECTIONS = [
  {
    id: "who-we-are",
    title: "Who we are and what this policy covers",
    body: (
      <>
        <p>
          FynkTech OMS (&ldquo;OMS&rdquo;, the &ldquo;Service&rdquo;) is an order, warehouse and
          delivery management platform operated by FynkTech
          (&ldquo;we&rdquo;, &ldquo;us&rdquo;). Online stores (&ldquo;merchants&rdquo;) use it to
          process orders, manage stock, book couriers, handle returns and keep their customers
          informed about their orders.
        </p>
        <p>This policy covers three groups of people:</p>
        <List
          items={[
            ["Merchants", "businesses that use OMS."],
            ["Team members", "people who sign in to OMS on behalf of a merchant or FynkTech."],
            ["Customers", "people who place an order with a merchant that uses OMS."],
          ]}
        />
        <p>
          For customer and order information, the merchant decides why and how it is used, and we
          process it on the merchant&rsquo;s behalf. For account information and the running of the
          Service itself, we are responsible for that decision.
        </p>
      </>
    ),
  },
  {
    id: "information-we-collect",
    title: "Information we collect",
    body: (
      <>
        <List
          items={[
            [
              "Account information",
              "name, email address, role, permissions and sign-in details of merchants and team members.",
            ],
            [
              "Customer and order information",
              "customer name, phone number, email address, delivery address and city, products ordered, order value, payment method and status, order notes and tags, and delivery and return history.",
            ],
            [
              "Connected service information",
              "the account identifiers, access credentials and settings needed to work with the sales channels, couriers and messaging accounts a merchant chooses to connect.",
            ],
            [
              "Messaging information",
              "when a merchant connects a business messaging account: its business account and phone number identifiers, message templates, the customer phone number a message is sent to, the message content, its delivery status and any reply the customer sends.",
            ],
            [
              "Photos and scans",
              "barcodes scanned and photos taken in OMS by team members, for example of a returned or damaged parcel. The camera is used only when a team member opens a scanning or photo screen and allows it.",
            ],
            [
              "Activity and technical information",
              "actions taken in an account, IP address, browser type, and the date and time of access.",
            ],
          ]}
        />
        <p>
          We receive this information from merchants and their team members, from the services a
          merchant connects, and automatically when the Service is used. OMS does not ask for or
          store customers&rsquo; full payment card numbers.
        </p>
      </>
    ),
  },
  {
    id: "how-we-use",
    title: "How we use information",
    body: (
      <>
        <p>We use information only to provide, protect and support the Service. That means to:</p>
        <ul className="list-disc space-y-2 pl-5 marker:text-slate-400">
          <li>receive, check, pack, dispatch and track orders, and process returns;</li>
          <li>book shipments and print airway bills and load sheets;</li>
          <li>send customers messages about their own orders on the merchant&rsquo;s behalf;</li>
          <li>keep stock, payment and delivery records accurate, and prepare reports for the merchant;</li>
          <li>help merchants spot incorrect addresses, repeated orders and likely delivery problems;</li>
          <li>sign people in, control access and keep a record of changes;</li>
          <li>give support, fix faults, prevent misuse and meet legal obligations.</li>
        </ul>
        <p>
          <strong className="font-semibold text-slate-900">
            We do not sell personal information, and we do not use customer or messaging information
            for our own advertising.
          </strong>
        </p>
      </>
    ),
  },
  {
    id: "messages",
    title: "Order messages to customers",
    body: (
      <>
        <p>
          A merchant may connect its own business messaging account, such as WhatsApp, to send
          customers updates about their orders: for example order confirmation, dispatch with
          tracking details, delivery or cancellation.
        </p>
        <List
          items={[
            [
              "Permission",
              "merchants are responsible for having the customer’s permission before messages are sent, and for sending only messages that relate to the order or that the customer agreed to receive.",
            ],
            [
              "Limited use",
              "we use a merchant’s messaging account only to provide the messaging features that merchant has turned on. One merchant’s messaging information is never used for another merchant.",
            ],
            [
              "Stopping messages",
              "customers can ask the store they ordered from to stop, block the sender in their messaging app, or write to us and we will pass the request to the store.",
            ],
            [
              "Disconnecting",
              "a merchant can ask us to disconnect its messaging account at any time, or remove our access from its own messaging account settings. We then stop sending messages through it.",
            ],
          ]}
        />
      </>
    ),
  },
  {
    id: "sharing",
    title: "Who we share information with",
    body: (
      <>
        <p>We share information only where it is needed to run the Service:</p>
        <List
          items={[
            [
              "Sales channels",
              "platforms the merchant connects, such as Shopify, to receive orders and send back their status.",
            ],
            [
              "Courier companies",
              "the delivery company chosen for an order, such as PostEx, Leopards, Barq Raftar or Smartlane, receives the name, phone number, address and parcel details needed to deliver it.",
            ],
            [
              "Messaging providers",
              "the provider of the messaging account the merchant connects, such as WhatsApp, receives the phone number and message content needed to deliver a message.",
            ],
            [
              "Hosting providers",
              "companies that host our application, database and sign-in system and process information on our behalf.",
            ],
            [
              "Fulfilment teams",
              "where a merchant uses FynkTech’s warehouse or dispatch services, authorised staff can see the orders they handle.",
            ],
            [
              "Legal reasons",
              "authorities or other parties where the law requires it, or where it is needed to protect people’s rights or safety.",
            ],
          ]}
        />
        <p>
          Sales channels, couriers and messaging providers also handle information under their own
          privacy policies.
        </p>
      </>
    ),
  },
  {
    id: "storage-security",
    title: "Storage and security",
    body: (
      <>
        <p>
          Connections to the Service are encrypted with HTTPS. Each merchant&rsquo;s records are kept
          separate, access depends on the role given to each team member, sign-in sessions expire,
          and important changes are recorded in an activity log.
        </p>
        <p>
          No online service can promise complete security. If we learn of a breach that affects
          personal information, we will inform the affected merchants and take the steps the law
          requires.
        </p>
        <p>
          Our hosting providers may store and process information in countries other than the one you
          live in.
        </p>
      </>
    ),
  },
  {
    id: "retention",
    title: "How long we keep information",
    body: (
      <p>
        We keep account, order and messaging information while the merchant&rsquo;s account is active
        and for as long afterwards as it is needed for accounting, courier settlement, disputes or
        legal obligations. When it is no longer needed, or when a valid deletion request is received,
        we delete it or remove the details that identify a person. Copies in backups are removed as
        those backups are replaced.
      </p>
    ),
  },
  {
    id: "data-deletion",
    title: "How to request deletion of your data",
    body: (
      <>
        <p>Anyone whose information is held in OMS can ask for it to be deleted:</p>
        <ol className="list-decimal space-y-2 pl-5 marker:text-slate-500">
          <li>
            Send an email to <Mail subject="Data Deletion Request" /> with the subject
            &ldquo;Data Deletion Request&rdquo;.
          </li>
          <li>
            <strong className="font-semibold text-slate-900">Customers:</strong> include the store
            name and the phone number or order number used for the order.{" "}
            <strong className="font-semibold text-slate-900">Merchants and team members:</strong>{" "}
            include the store name and the email address of the account.
          </li>
          <li>
            We may ask for a detail that confirms the request is really yours. Please do not send
            passwords or verification codes.
          </li>
        </ol>
        <p>
          We complete valid requests within 30 days and confirm by email. If some records must be
          kept by law or to settle an open order or payment, we will tell you which and why. For
          customer requests, we work with the store the order was placed with.
        </p>
      </>
    ),
  },
  {
    id: "your-rights",
    title: "Your rights and choices",
    body: (
      <p>
        Depending on where you live, you may have the right to see the information held about you,
        correct it, delete it, receive a copy, or object to or limit its use. Customers can contact
        the store they ordered from, or write to us at <Mail subject="Privacy Request" />. You may
        also complain to your local data protection authority.
      </p>
    ),
  },
  {
    id: "cookies",
    title: "Cookies and browser storage",
    body: (
      <p>
        OMS uses your browser&rsquo;s storage to keep you signed in and remember your settings. We do
        not use advertising cookies in OMS. Clearing your browser&rsquo;s storage will sign you out.
      </p>
    ),
  },
  {
    id: "children",
    title: "Children",
    body: (
      <p>
        OMS is a business tool and is not intended for anyone under 18. If you believe a child has
        given us personal information, please contact us and we will delete it.
      </p>
    ),
  },
  {
    id: "changes",
    title: "Changes to this policy",
    body: (
      <p>
        We may update this policy as the Service changes. The date at the top shows the latest
        version. If a change significantly affects how personal information is used, we will inform
        merchants in OMS or by email.
      </p>
    ),
  },
  {
    id: "contact",
    title: "Contact us",
    body: (
      <address className="not-italic">
        <strong className="font-semibold text-slate-900">FynkTech</strong>
        <br />
        206-CCA2-6C, Phase 6 DHA, Lahore 54792, Pakistan
        <br />
        Email: <Mail />
      </address>
    ),
  },
];

export default function PrivacyPage() {
  return (
    <div className="landing min-h-screen">
      <header className="landing__nav">
        <Link href="/" className="landing__nav-brand" aria-label="FynkTech OMS home">
          <BrandLogo className="landing__nav-logo" alt="" />
          <span className="landing__nav-name">FynkTech OMS</span>
        </Link>
        <span />
        <div className="landing__nav-actions">
          <Link href="/login" className="landing__btn landing__btn--primary landing__btn--sm">
            Sign in
          </Link>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-5 py-12 sm:px-8 sm:py-16">
        <div className="max-w-3xl">
          <h1 className="font-display text-4xl font-semibold tracking-tight text-slate-900 sm:text-5xl">
            Privacy Policy
          </h1>
          <p className="mt-3 text-sm text-slate-500">Last updated: {UPDATED}</p>
          <p className="mt-6 text-lg leading-relaxed text-slate-700">
            This policy explains what information FynkTech OMS handles, why, who it is shared with,
            and how you can have it corrected or deleted.
          </p>
        </div>

        <div className="mt-12 grid gap-12 lg:grid-cols-[16rem_minmax(0,1fr)]">
          <nav aria-label="Contents" className="hidden lg:block">
            <ol className="sticky top-24 space-y-2.5 border-l border-slate-200 pl-4 text-sm text-slate-600">
              {SECTIONS.map((s) => (
                <li key={s.id}>
                  <a href={`#${s.id}`} className="hover:underline">
                    {s.title}
                  </a>
                </li>
              ))}
            </ol>
          </nav>

          <div className="max-w-3xl space-y-12">
            {SECTIONS.map((s, i) => (
              <section key={s.id} id={s.id} className="scroll-mt-24">
                <h2 className="font-display text-2xl font-semibold tracking-tight text-slate-900">
                  {i + 1}. {s.title}
                </h2>
                <div className="mt-4 space-y-4 leading-relaxed text-slate-700">{s.body}</div>
              </section>
            ))}
          </div>
        </div>
      </main>

      <footer className="landing__footer landing__band--dark">
        <div className="landing__footer-inner">
          <p>© {new Date().getFullYear()} FynkTech · Order · Warehouse · Finance</p>
          <div className="landing__footer-links">
            <Link href="/">Home</Link>
            <Link href="/login">Sign in</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
