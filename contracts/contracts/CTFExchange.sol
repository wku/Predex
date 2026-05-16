// SPDX-License-Identifier: MIT
pragma solidity ^0.8.27;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {ECDSA} from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import {AccessControl} from "@openzeppelin/contracts/access/AccessControl.sol";
import {Pausable} from "@openzeppelin/contracts/utils/Pausable.sol";

interface IConditionalTokens {
    function balanceOf(address owner, bytes32 positionId) external view returns (uint256);
    function safeTransferFrom(address from, address to, bytes32 positionId, uint256 amount) external;
    function splitPosition(bytes32 conditionId, uint256 amount) external;
    function mergePositions(bytes32 conditionId, uint256 amount, address recipient) external;
    function getPositionId(bytes32 conditionId, uint8 outcomeIndex) external pure returns (bytes32);
}

/// @title CTFExchange
/// @notice Off-chain matching, on-chain settlement. EIP-712 подписи на ордерах.
/// @dev Три режима settlement:
///      NORMAL — BUY против SELL одного tokenId (P2P swap)
///      MINT   — два BUY на противоположные outcomes (split USDC → YES+NO)
///      MERGE  — два SELL на противоположные outcomes (merge YES+NO → USDC)
///
///      Округление в MINT/MERGE: пара независимых целочисленных делений почти
///      никогда не даёт идеальной суммы. Применяем Вариант D:
///      MINT:  sum(payments) >= fillAmount, излишек <= TOLERANCE_WEI → feeReceiver
///      MERGE: sum(payouts)  <= fillAmount, недостача <= TOLERANCE_WEI → feeReceiver
///      Биржа никогда не доплачивает из своего pool.
contract CTFExchange is EIP712, AccessControl, Pausable {
    using SafeERC20 for IERC20;
    using ECDSA for bytes32;

    bytes32 public constant OPERATOR_ROLE = keccak256("OPERATOR_ROLE");
    bytes32 public constant ADMIN_ROLE = keccak256("ADMIN_ROLE");

    /// @dev Должно ТОЧНО соответствовать структуре Order в backend (eip712.py).
    bytes32 public constant ORDER_TYPEHASH = keccak256(
        "Order(uint256 salt,address maker,uint256 tokenId,uint256 makerAmount,uint256 takerAmount,uint8 side,uint256 expiration,uint256 nonce)"
    );

    enum Side {
        BUY,
        SELL
    }

    /// @dev SELL: maker отдаёт `makerAmount` tokens, хочет `takerAmount` USDC.
    ///      BUY:  maker отдаёт `makerAmount` USDC, хочет `takerAmount` tokens.
    struct Order {
        uint256 salt;
        address maker;
        uint256 tokenId;
        uint256 makerAmount;
        uint256 takerAmount;
        Side side;
        uint256 expiration;
        uint256 nonce;
        bytes signature;
    }

    uint256 public constant FEE_DENOMINATOR = 10_000;
    uint256 public constant MAX_FEE_BPS_LIMIT = 500;

    /// @notice Максимальная допустимая разница между sum(payments) и fillAmount
    ///         в MINT/MERGE из-за целочисленного округления. 4 wei micro-USDC
    ///         = 4e-6 USDC, заведомо больше теоретического максимума (2 wei от
    ///         двух округлений вниз) с запасом.
    uint256 public constant TOLERANCE_WEI = 4;

    uint256 public maxFeeBps = 50;

    error InvalidSignature();
    error OrderExpired();
    error OrderCancelled();
    error AlreadyCancelled();
    error InvalidAmount();
    error InvalidNonce();
    error FeeTooHigh();
    error NotComplementary();
    error InvalidMatchType();
    error OverFill();
    error CrossingFailed();
    error ZeroAddress();
    error NotMaker();
    error TokenIdMismatch();

    event OrderFilled(
        bytes32 indexed orderHash,
        address indexed maker,
        Side side,
        uint256 makerAmountFilled,
        uint256 takerAmountFilled,
        uint256 fee
    );
    /// @dev Переименовано из OrderCancelled_ для устранения конфликта имён с error
    event OrderCancellationLogged(bytes32 indexed orderHash, address indexed maker);
    event NonceIncremented(address indexed maker, uint256 newNonce);
    event NormalSettlement(
        bytes32 indexed makerHash, bytes32 indexed takerHash, uint256 tokenId, uint256 fillAmount, uint256 settledUsdc
    );
    event MintSettlement(
        bytes32 indexed conditionId, address indexed buyer1, address indexed buyer2, uint256 fillAmount, uint256 excessToFee
    );
    event MergeSettlement(
        bytes32 indexed conditionId, address indexed seller1, address indexed seller2, uint256 fillAmount, uint256 retainedByFee
    );
    event FeeReceiverUpdated(address indexed oldReceiver, address indexed newReceiver);
    event MaxFeeBpsUpdated(uint256 oldValue, uint256 newValue);

    IConditionalTokens public immutable ctf;
    IERC20 public immutable collateral;
    address public feeReceiver;

    /// @notice orderHash → сколько уже исполнено.
    /// @dev    SELL: filled в tokens. BUY: filled в USDC.
    mapping(bytes32 => uint256) public filledAmount;
    mapping(bytes32 => bool) public cancelled;
    mapping(address => uint256) public nonces;

    constructor(
        address _ctf,
        address _collateral,
        address _admin,
        address _operator,
        address _feeReceiver
    ) EIP712("CTFExchange", "1") {
        if (_ctf == address(0) || _collateral == address(0) || _admin == address(0) || _feeReceiver == address(0)) {
            revert ZeroAddress();
        }
        ctf = IConditionalTokens(_ctf);
        collateral = IERC20(_collateral);
        feeReceiver = _feeReceiver;

        _grantRole(DEFAULT_ADMIN_ROLE, _admin);
        _grantRole(ADMIN_ROLE, _admin);
        _grantRole(OPERATOR_ROLE, _operator);
    }

    // ============================================================
    // Hashing
    // ============================================================

    function hashOrder(Order calldata order) public view returns (bytes32) {
        return _hashTypedDataV4(
            keccak256(
                abi.encode(
                    ORDER_TYPEHASH,
                    order.salt,
                    order.maker,
                    order.tokenId,
                    order.makerAmount,
                    order.takerAmount,
                    uint8(order.side),
                    order.expiration,
                    order.nonce
                )
            )
        );
    }

    function _verifyOrder(Order calldata order) internal view returns (bytes32 orderHash) {
        orderHash = hashOrder(order);

        if (block.timestamp > order.expiration) revert OrderExpired();
        if (cancelled[orderHash]) revert OrderCancelled();
        if (order.nonce != nonces[order.maker]) revert InvalidNonce();
        if (order.makerAmount == 0 || order.takerAmount == 0) revert InvalidAmount();

        address signer = orderHash.recover(order.signature);
        if (signer != order.maker) revert InvalidSignature();
    }

    // ============================================================
    // User
    // ============================================================

    function cancelOrder(Order calldata order) external {
        if (msg.sender != order.maker) revert NotMaker();
        bytes32 orderHash = hashOrder(order);
        if (cancelled[orderHash]) revert AlreadyCancelled();
        cancelled[orderHash] = true;
        emit OrderCancellationLogged(orderHash, msg.sender);
    }

    function incrementNonce() external {
        unchecked {
            nonces[msg.sender]++;
        }
        emit NonceIncremented(msg.sender, nonces[msg.sender]);
    }

    // ============================================================
    // Operator: NORMAL fill
    // ============================================================

    function fillOrder(
        Order calldata makerOrder,
        Order calldata takerOrder,
        uint256 fillAmount,
        uint256 makerFeeBps,
        uint256 takerFeeBps
    ) external onlyRole(OPERATOR_ROLE) whenNotPaused {
        if (makerOrder.tokenId != takerOrder.tokenId) revert NotComplementary();
        if (makerOrder.side == takerOrder.side) revert InvalidMatchType();
        if (makerFeeBps > maxFeeBps || takerFeeBps > maxFeeBps) revert FeeTooHigh();
        if (fillAmount == 0) revert InvalidAmount();

        bytes32 makerHash = _verifyOrder(makerOrder);
        bytes32 takerHash = _verifyOrder(takerOrder);

        _settleNormal(makerOrder, takerOrder, makerHash, takerHash, fillAmount, makerFeeBps, takerFeeBps);
    }

    function _settleNormal(
        Order calldata makerOrder,
        Order calldata takerOrder,
        bytes32 makerHash,
        bytes32 takerHash,
        uint256 fillAmount,
        uint256 makerFeeBps,
        uint256 takerFeeBps
    ) internal {
        Order calldata sellOrder = makerOrder.side == Side.SELL ? makerOrder : takerOrder;
        Order calldata buyOrder = makerOrder.side == Side.BUY ? makerOrder : takerOrder;

        bytes32 sellHash = makerOrder.side == Side.SELL ? makerHash : takerHash;
        bytes32 buyHash = makerOrder.side == Side.BUY ? makerHash : takerHash;

        // SELL: filled в tokens, cap по makerAmount
        if (filledAmount[sellHash] + fillAmount > sellOrder.makerAmount) revert OverFill();

        // BUY: filled в USDC. Используем точное сравнение без округления:
        // вместо `tokens_filled + fillAmount <= takerAmount` (где tokens_filled
        // = filled_USDC * takerAmount / makerAmount округляется вниз и накапливает
        // ошибку), считаем: usdc_for_fillAmount + filled_USDC <= makerAmount,
        // что эквивалентно но без потери точности.
        uint256 buyerUsdc = (buyOrder.makerAmount * fillAmount) / buyOrder.takerAmount;
        uint256 sellerUsdc = (sellOrder.takerAmount * fillAmount) / sellOrder.makerAmount;
        if (buyerUsdc < sellerUsdc) revert CrossingFailed();

        // Execute at maker's price
        uint256 settledUsdc = makerOrder.side == Side.SELL ? sellerUsdc : buyerUsdc;

        if (filledAmount[buyHash] + settledUsdc > buyOrder.makerAmount) revert OverFill();

        uint256 makerFee = (settledUsdc * makerFeeBps) / FEE_DENOMINATOR;
        uint256 takerFee = (settledUsdc * takerFeeBps) / FEE_DENOMINATOR;

        ctf.safeTransferFrom(sellOrder.maker, buyOrder.maker, bytes32(sellOrder.tokenId), fillAmount);

        uint256 sellerProceeds = settledUsdc - makerFee - takerFee;
        if (sellerProceeds > 0) {
            collateral.safeTransferFrom(buyOrder.maker, sellOrder.maker, sellerProceeds);
        }
        if (makerFee + takerFee > 0) {
            collateral.safeTransferFrom(buyOrder.maker, feeReceiver, makerFee + takerFee);
        }

        filledAmount[sellHash] += fillAmount;
        filledAmount[buyHash] += settledUsdc;

        emit OrderFilled(
            makerHash,
            makerOrder.maker,
            makerOrder.side,
            makerOrder.side == Side.SELL ? fillAmount : settledUsdc,
            makerOrder.side == Side.SELL ? settledUsdc : fillAmount,
            makerFee
        );
        emit OrderFilled(
            takerHash,
            takerOrder.maker,
            takerOrder.side,
            takerOrder.side == Side.SELL ? fillAmount : settledUsdc,
            takerOrder.side == Side.SELL ? settledUsdc : fillAmount,
            takerFee
        );
        emit NormalSettlement(makerHash, takerHash, sellOrder.tokenId, fillAmount, settledUsdc);
    }

    // ============================================================
    // Operator: MINT fill
    // ============================================================

    /// @notice Два BUY на противоположные outcomes одного condition.
    /// @dev Вариант D: sum(b1+b2) >= fillAmount, excess <= TOLERANCE_WEI идёт feeReceiver.
    function fillOrderMint(
        Order calldata buyer1,
        Order calldata buyer2,
        bytes32 conditionId,
        uint256 fillAmount,
        uint256 fee1Bps,
        uint256 fee2Bps
    ) external onlyRole(OPERATOR_ROLE) whenNotPaused {
        if (buyer1.side != Side.BUY || buyer2.side != Side.BUY) revert InvalidMatchType();
        if (buyer1.tokenId == buyer2.tokenId) revert NotComplementary();
        if (fee1Bps > maxFeeBps || fee2Bps > maxFeeBps) revert FeeTooHigh();
        if (fillAmount == 0) revert InvalidAmount();

        // Проверка что tokenId-ы действительно YES+NO одного conditionId
        bytes32 yesId = ctf.getPositionId(conditionId, 0);
        bytes32 noId = ctf.getPositionId(conditionId, 1);
        bytes32 b1Id = bytes32(buyer1.tokenId);
        bytes32 b2Id = bytes32(buyer2.tokenId);
        bool b1IsYes = b1Id == yesId;
        bool b1IsNo = b1Id == noId;
        bool b2IsYes = b2Id == yesId;
        bool b2IsNo = b2Id == noId;
        if (!((b1IsYes && b2IsNo) || (b1IsNo && b2IsYes))) revert TokenIdMismatch();

        bytes32 hash1 = _verifyOrder(buyer1);
        bytes32 hash2 = _verifyOrder(buyer2);

        // Сколько USDC платит каждый buyer
        uint256 b1Payment = (fillAmount * buyer1.makerAmount) / buyer1.takerAmount;
        uint256 b2Payment = (fillAmount * buyer2.makerAmount) / buyer2.takerAmount;
        uint256 sumPayments = b1Payment + b2Payment;

        // Вариант D: sum >= fillAmount, излишек в пределах TOLERANCE
        if (sumPayments < fillAmount) revert CrossingFailed();
        uint256 excess = sumPayments - fillAmount;
        if (excess > TOLERANCE_WEI) revert CrossingFailed();

        // Overfill cap. BUY filled в USDC, сравниваем с makerAmount напрямую
        if (filledAmount[hash1] + b1Payment > buyer1.makerAmount) revert OverFill();
        if (filledAmount[hash2] + b2Payment > buyer2.makerAmount) revert OverFill();

        uint256 fee1 = (b1Payment * fee1Bps) / FEE_DENOMINATOR;
        uint256 fee2 = (b2Payment * fee2Bps) / FEE_DENOMINATOR;

        // Тяним USDC с buyers
        collateral.safeTransferFrom(buyer1.maker, address(this), b1Payment);
        if (fee1 > 0) collateral.safeTransferFrom(buyer1.maker, feeReceiver, fee1);
        collateral.safeTransferFrom(buyer2.maker, address(this), b2Payment);
        if (fee2 > 0) collateral.safeTransferFrom(buyer2.maker, feeReceiver, fee2);

        // Излишек (если был) сразу отправляем feeReceiver, биржа держит ровно fillAmount
        if (excess > 0) {
            collateral.safeTransfer(feeReceiver, excess);
        }

        collateral.forceApprove(address(ctf), fillAmount);
        ctf.splitPosition(conditionId, fillAmount);

        ctf.safeTransferFrom(address(this), buyer1.maker, b1Id, fillAmount);
        ctf.safeTransferFrom(address(this), buyer2.maker, b2Id, fillAmount);

        filledAmount[hash1] += b1Payment;
        filledAmount[hash2] += b2Payment;

        emit OrderFilled(hash1, buyer1.maker, Side.BUY, b1Payment, fillAmount, fee1);
        emit OrderFilled(hash2, buyer2.maker, Side.BUY, b2Payment, fillAmount, fee2);
        emit MintSettlement(conditionId, buyer1.maker, buyer2.maker, fillAmount, excess);
    }

    // ============================================================
    // Operator: MERGE fill
    // ============================================================

    /// @notice Два SELL на противоположные outcomes одного condition.
    /// @dev Вариант D: sum(s1+s2) <= fillAmount, shortfall <= TOLERANCE_WEI остаётся feeReceiver.
    function fillOrderMerge(
        Order calldata seller1,
        Order calldata seller2,
        bytes32 conditionId,
        uint256 fillAmount,
        uint256 fee1Bps,
        uint256 fee2Bps
    ) external onlyRole(OPERATOR_ROLE) whenNotPaused {
        if (seller1.side != Side.SELL || seller2.side != Side.SELL) revert InvalidMatchType();
        if (seller1.tokenId == seller2.tokenId) revert NotComplementary();
        if (fee1Bps > maxFeeBps || fee2Bps > maxFeeBps) revert FeeTooHigh();
        if (fillAmount == 0) revert InvalidAmount();

        // Проверка соответствия tokenId conditionId
        bytes32 yesId = ctf.getPositionId(conditionId, 0);
        bytes32 noId = ctf.getPositionId(conditionId, 1);
        bytes32 s1Id = bytes32(seller1.tokenId);
        bytes32 s2Id = bytes32(seller2.tokenId);
        if (!((s1Id == yesId && s2Id == noId) || (s1Id == noId && s2Id == yesId))) revert TokenIdMismatch();

        bytes32 hash1 = _verifyOrder(seller1);
        bytes32 hash2 = _verifyOrder(seller2);

        // SELL filled в tokens
        if (filledAmount[hash1] + fillAmount > seller1.makerAmount) revert OverFill();
        if (filledAmount[hash2] + fillAmount > seller2.makerAmount) revert OverFill();

        // Сколько USDC получает каждый seller по своей цене
        uint256 s1Payout = (fillAmount * seller1.takerAmount) / seller1.makerAmount;
        uint256 s2Payout = (fillAmount * seller2.takerAmount) / seller2.makerAmount;
        uint256 sumPayouts = s1Payout + s2Payout;

        // Вариант D зеркальный: sum <= fillAmount, shortfall в пределах TOLERANCE
        if (sumPayouts > fillAmount) revert CrossingFailed();
        uint256 shortfall = fillAmount - sumPayouts;
        if (shortfall > TOLERANCE_WEI) revert CrossingFailed();

        // Тяним токены, делаем merge
        ctf.safeTransferFrom(seller1.maker, address(this), s1Id, fillAmount);
        ctf.safeTransferFrom(seller2.maker, address(this), s2Id, fillAmount);
        ctf.mergePositions(conditionId, fillAmount, address(this));

        // У биржи теперь fillAmount USDC. Раздаём sellers их payouts (за вычетом fees),
        // shortfall остаётся бирже и сразу уходит feeReceiver
        uint256 fee1 = (s1Payout * fee1Bps) / FEE_DENOMINATOR;
        uint256 fee2 = (s2Payout * fee2Bps) / FEE_DENOMINATOR;

        if (s1Payout > fee1) collateral.safeTransfer(seller1.maker, s1Payout - fee1);
        if (s2Payout > fee2) collateral.safeTransfer(seller2.maker, s2Payout - fee2);

        uint256 feeTotal = fee1 + fee2 + shortfall;
        if (feeTotal > 0) collateral.safeTransfer(feeReceiver, feeTotal);

        filledAmount[hash1] += fillAmount;
        filledAmount[hash2] += fillAmount;

        emit OrderFilled(hash1, seller1.maker, Side.SELL, fillAmount, s1Payout, fee1);
        emit OrderFilled(hash2, seller2.maker, Side.SELL, fillAmount, s2Payout, fee2);
        emit MergeSettlement(conditionId, seller1.maker, seller2.maker, fillAmount, shortfall);
    }

    // ============================================================
    // Views
    // ============================================================

    function isValidOrder(Order calldata order) external view returns (bool valid, string memory reason) {
        bytes32 orderHash = hashOrder(order);
        if (block.timestamp > order.expiration) return (false, "expired");
        if (cancelled[orderHash]) return (false, "cancelled");
        if (order.nonce != nonces[order.maker]) return (false, "stale nonce");
        if (order.makerAmount == 0 || order.takerAmount == 0) return (false, "zero amount");

        address signer;
        try this._tryRecover(orderHash, order.signature) returns (address s) {
            signer = s;
        } catch {
            return (false, "bad signature");
        }
        if (signer != order.maker) return (false, "wrong signer");
        return (true, "");
    }

    function _tryRecover(bytes32 hash, bytes calldata signature) external pure returns (address) {
        return hash.recover(signature);
    }

    // ============================================================
    // Admin
    // ============================================================

    function setFeeReceiver(address _feeReceiver) external onlyRole(ADMIN_ROLE) {
        if (_feeReceiver == address(0)) revert ZeroAddress();
        emit FeeReceiverUpdated(feeReceiver, _feeReceiver);
        feeReceiver = _feeReceiver;
    }

    function setMaxFeeBps(uint256 _maxFeeBps) external onlyRole(ADMIN_ROLE) {
        if (_maxFeeBps > MAX_FEE_BPS_LIMIT) revert FeeTooHigh();
        emit MaxFeeBpsUpdated(maxFeeBps, _maxFeeBps);
        maxFeeBps = _maxFeeBps;
    }

    function pause() external onlyRole(ADMIN_ROLE) {
        _pause();
    }

    function unpause() external onlyRole(ADMIN_ROLE) {
        _unpause();
    }
}
