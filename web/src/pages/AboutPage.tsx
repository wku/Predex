export function AboutPage() {
  return (
    <>
      <h1>About Predex</h1>
      <div className="card">
        <div className="prose">
          <p>
            Predex is a prediction market platform built on Arbitrum. Trade binary outcomes
            of real-world events with USDC-collateralised conditional tokens.
          </p>

          <h2>How it works</h2>
          <p>
            Each market resolves to YES or NO. You can buy or sell YES and NO tokens between
            $0.00 and $1.00. After resolution, the winning side redeems 1 USDC per token.
          </p>

          <h2>Architecture</h2>
          <ul>
            <li>
              <strong>Conditional Tokens</strong> - on-chain registry of YES/NO positions,
              backed by USDC collateral.
            </li>
            <li>
              <strong>CLOB</strong> - off-chain matching of EIP-712 signed orders, on-chain
              settlement through the CTFExchange contract.
            </li>
            <li>
              <strong>Non-custodial</strong> - your wallet signs every order, your private
              key never leaves the browser.
            </li>
          </ul>

          <h2>Network</h2>
          <p>
            Predex runs on Arbitrum One mainnet with a development environment on Arbitrum
            Sepolia. All settlement transactions are visible on the public blockchain.
          </p>
        </div>
      </div>
    </>
  );
}
