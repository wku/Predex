export function TermsPage() {
  return (
    <>
      <h1>Terms of Service</h1>
      <div className="card">
        <div className="prose">
          <p className="muted">Last updated: 2026-05-16</p>

          <h2>1. Acceptance</h2>
          <p>
            By connecting a wallet and placing orders on Predex, you agree to these terms.
            If you do not agree, do not use the platform.
          </p>

          <h2>2. Eligibility</h2>
          <p>
            You confirm that you are of legal age in your jurisdiction and that participation
            in prediction markets is not prohibited where you reside. You are solely
            responsible for compliance with local regulations.
          </p>

          <h2>3. Non-custodial service</h2>
          <p>
            Predex is a non-custodial interface. We do not hold your funds, do not have
            access to your private keys, and cannot reverse on-chain transactions.
          </p>

          <h2>4. Risk disclosure</h2>
          <p>
            Trading prediction markets involves financial risk. Token prices may fluctuate
            and the losing side of a resolved market receives zero payout. Do not trade
            with funds you cannot afford to lose.
          </p>

          <h2>5. Market resolution</h2>
          <p>
            Markets are resolved by the platform administrator according to the question
            text. Resolution is final once posted on-chain. Disputes should be raised
            through official channels before resolution.
          </p>

          <h2>6. Prohibited use</h2>
          <ul>
            <li>Market manipulation, wash trading, spoofing</li>
            <li>Use of the platform for money laundering or terrorist financing</li>
            <li>Automated abuse of public endpoints</li>
            <li>Sanctions-violating jurisdictions and addresses</li>
          </ul>

          <h2>7. Liability</h2>
          <p>
            The service is provided as is. Predex and its operators are not liable for
            losses arising from smart contract bugs, network outages, third-party wallet
            issues, or user error.
          </p>

          <h2>8. Changes</h2>
          <p>
            These terms may be updated. Continued use after publication of revised terms
            constitutes acceptance.
          </p>
        </div>
      </div>
    </>
  );
}
