export function PrivacyPage() {
  return (
    <>
      <h1>Privacy Policy</h1>
      <div className="card">
        <div className="prose">
          <p className="muted">Last updated: 2026-05-16</p>

          <h2>1. Data we collect</h2>
          <ul>
            <li>Public wallet addresses you connect to the interface</li>
            <li>Signed EIP-712 orders and cancellations you submit</li>
            <li>Standard HTTP request metadata (IP, user-agent, timestamps)</li>
          </ul>

          <h2>2. Data we do not collect</h2>
          <p>
            We do not collect names, emails, government IDs, or any other personally
            identifying information. Predex does not require account registration.
          </p>

          <h2>3. On-chain data</h2>
          <p>
            All trades settle on Arbitrum. On-chain data is public, permanent, and outside
            of our control. Wallet addresses and transactions are visible to anyone.
          </p>

          <h2>4. Cookies and analytics</h2>
          <p>
            The interface uses a minimal set of cookies and local storage required for
            wallet sessions and UI preferences. No third-party advertising trackers.
          </p>

          <h2>5. Data retention</h2>
          <p>
            Order and trade records are retained for as long as the platform is operated,
            for the purposes of audit, dispute resolution, and regulatory compliance.
          </p>

          <h2>6. Your rights</h2>
          <p>
            You can disconnect your wallet at any time. On-chain transactions cannot be
            erased. For data deletion requests of off-chain records, contact the platform
            operator.
          </p>

          <h2>7. Contact</h2>
          <p>
            Questions about this policy can be sent through the official communication
            channels listed in the documentation.
          </p>
        </div>
      </div>
    </>
  );
}
