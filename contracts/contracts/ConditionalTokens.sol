// SPDX-License-Identifier: MIT
pragma solidity ^0.8.27;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {AccessControl} from "@openzeppelin/contracts/access/AccessControl.sol";

/// @title ConditionalTokens
/// @notice Реестр YES/NO позиций для бинарного prediction market. USDC collateral.
/// @dev Не ERC1155, а простой mapping. ERC1155-интерфейс не нужен бирже -
///      она работает напрямую через balanceOf/safeTransferFrom этого контракта.
///
///      ORACLE_ROLE — доверенная роль которая может вызывать reportPayout. В v1
///      это admin адрес (централизованная резолюция), в будущем может быть
///      отдельный OracleAdapter с optimistic dispute механизмом.
///
///      Trusted exchange: адрес имеющий неограниченный доступ к балансам всех
///      пользователей (для бесшовного matching без отдельного approve). Это
///      сознательный custodial trade-off ради UX. Смена exchange двухступенчатая.
contract ConditionalTokens is AccessControl {
    using SafeERC20 for IERC20;

    bytes32 public constant ORACLE_ROLE = keccak256("ORACLE_ROLE");
    bytes32 public constant ADMIN_ROLE = keccak256("ADMIN_ROLE");

    error InvalidCondition();
    error ConditionResolved();
    error ConditionNotResolved();
    error InsufficientBalance();
    error InvalidAmount();
    error InvalidPayout();
    error NotAuthorized();
    error ConditionExists();
    error ZeroAddress();
    error NoPendingExchange();
    error TimelockNotElapsed();

    event ConditionPrepared(bytes32 indexed conditionId, address indexed oracle, bytes32 questionId);
    event PositionSplit(address indexed user, bytes32 indexed conditionId, uint256 amount);
    event PositionsMerged(address indexed user, bytes32 indexed conditionId, uint256 amount, address recipient);
    event PositionTransfer(address indexed from, address indexed to, bytes32 indexed positionId, uint256 amount);
    event PayoutReported(bytes32 indexed conditionId, uint256 yesPayout, uint256 noPayout);
    event PositionRedeemed(
        address indexed user, bytes32 indexed conditionId, uint8 outcomeIndex, uint256 amount, uint256 payout
    );
    event ApprovalForAll(address indexed owner, address indexed operator, bool approved);
    event ExchangeProposed(address indexed pendingExchange, uint256 effectiveAt);
    event ExchangeUpdated(address indexed oldExchange, address indexed newExchange);

    struct Condition {
        address oracle;        // legacy поле для совместимости фронта, не используется в auth
        bytes32 questionId;
        bool resolved;
        uint256 yesPayout;
        uint256 noPayout;
    }

    /// @notice Таймлок на смену exchange (защита от компрометации admin)
    uint256 public constant EXCHANGE_TIMELOCK = 24 hours;

    IERC20 public immutable collateral;
    address public exchange;
    address public pendingExchange;
    uint256 public exchangeEffectiveAt;

    mapping(bytes32 => Condition) public conditions;
    mapping(address => mapping(bytes32 => uint256)) public balanceOf;
    mapping(address => mapping(address => bool)) public isApprovedForAll;

    constructor(address _collateral, address _admin, address _oracle) {
        if (_collateral == address(0) || _admin == address(0) || _oracle == address(0)) revert ZeroAddress();
        collateral = IERC20(_collateral);

        _grantRole(DEFAULT_ADMIN_ROLE, _admin);
        _grantRole(ADMIN_ROLE, _admin);
        _grantRole(ORACLE_ROLE, _oracle);
    }

    // ============================================================
    // Admin: exchange с таймлоком
    // ============================================================

    /// @notice Предложить нового exchange. Применяется через EXCHANGE_TIMELOCK
    function proposeExchange(address _exchange) external onlyRole(ADMIN_ROLE) {
        if (_exchange == address(0)) revert ZeroAddress();
        pendingExchange = _exchange;
        exchangeEffectiveAt = block.timestamp + EXCHANGE_TIMELOCK;
        emit ExchangeProposed(_exchange, exchangeEffectiveAt);
    }

    /// @notice Применить proposed exchange. Любой может вызвать после таймлока
    function applyExchange() external {
        if (pendingExchange == address(0)) revert NoPendingExchange();
        if (block.timestamp < exchangeEffectiveAt) revert TimelockNotElapsed();
        emit ExchangeUpdated(exchange, pendingExchange);
        exchange = pendingExchange;
        pendingExchange = address(0);
        exchangeEffectiveAt = 0;
    }

    /// @notice Создать condition. Только admin.
    /// @param oracle Информационное поле (исторически проверялось здесь, теперь auth через ORACLE_ROLE)
    /// @param questionId Уникальный идентификатор вопроса (для одного oracle)
    function prepareCondition(address oracle, bytes32 questionId)
        external
        onlyRole(ADMIN_ROLE)
        returns (bytes32 conditionId)
    {
        if (oracle == address(0)) revert InvalidCondition();
        conditionId = keccak256(abi.encode(oracle, questionId));
        if (conditions[conditionId].oracle != address(0)) revert ConditionExists();

        conditions[conditionId] = Condition({
            oracle: oracle,
            questionId: questionId,
            resolved: false,
            yesPayout: 0,
            noPayout: 0
        });

        emit ConditionPrepared(conditionId, oracle, questionId);
    }

    // ============================================================
    // Position ID
    // ============================================================

    /// @notice positionId детерминированно выводится из conditionId + outcome
    /// @param outcomeIndex 0 = YES, 1 = NO
    function getPositionId(bytes32 conditionId, uint8 outcomeIndex) public pure returns (bytes32) {
        return keccak256(abi.encode(conditionId, outcomeIndex));
    }

    // ============================================================
    // Split / Merge
    // ============================================================

    function splitPosition(bytes32 conditionId, uint256 amount) external {
        if (amount == 0) revert InvalidAmount();
        Condition storage c = conditions[conditionId];
        if (c.oracle == address(0)) revert InvalidCondition();
        if (c.resolved) revert ConditionResolved();

        collateral.safeTransferFrom(msg.sender, address(this), amount);

        bytes32 yesId = getPositionId(conditionId, 0);
        bytes32 noId = getPositionId(conditionId, 1);

        balanceOf[msg.sender][yesId] += amount;
        balanceOf[msg.sender][noId] += amount;

        emit PositionSplit(msg.sender, conditionId, amount);
    }

    function mergePositions(bytes32 conditionId, uint256 amount, address recipient) external {
        if (amount == 0) revert InvalidAmount();
        if (recipient == address(0)) revert ZeroAddress();
        Condition storage c = conditions[conditionId];
        if (c.oracle == address(0)) revert InvalidCondition();

        bytes32 yesId = getPositionId(conditionId, 0);
        bytes32 noId = getPositionId(conditionId, 1);

        if (balanceOf[msg.sender][yesId] < amount) revert InsufficientBalance();
        if (balanceOf[msg.sender][noId] < amount) revert InsufficientBalance();

        unchecked {
            balanceOf[msg.sender][yesId] -= amount;
            balanceOf[msg.sender][noId] -= amount;
        }

        collateral.safeTransfer(recipient, amount);
        emit PositionsMerged(msg.sender, conditionId, amount, recipient);
    }

    // ============================================================
    // Transfers
    // ============================================================

    /// @notice Transfer позиций. Exchange имеет trusted access.
    function safeTransferFrom(address from, address to, bytes32 positionId, uint256 amount) external {
        if (amount == 0) revert InvalidAmount();
        if (to == address(0)) revert ZeroAddress();
        if (msg.sender != from && msg.sender != exchange && !isApprovedForAll[from][msg.sender]) {
            revert NotAuthorized();
        }
        if (balanceOf[from][positionId] < amount) revert InsufficientBalance();

        unchecked {
            balanceOf[from][positionId] -= amount;
        }
        balanceOf[to][positionId] += amount;
        emit PositionTransfer(from, to, positionId, amount);
    }

    function setApprovalForAll(address operator, bool approved) external {
        if (operator == msg.sender) revert NotAuthorized();
        isApprovedForAll[msg.sender][operator] = approved;
        emit ApprovalForAll(msg.sender, operator, approved);
    }

    // ============================================================
    // Resolution
    // ============================================================

    /// @notice Зафиксировать payout. Вызывается ORACLE_ROLE.
    /// @dev payouts[0] = YES payout, payouts[1] = NO. Сумма == 1 (binary market).
    function reportPayout(bytes32 conditionId, uint256[2] calldata payouts) external onlyRole(ORACLE_ROLE) {
        Condition storage c = conditions[conditionId];
        if (c.oracle == address(0)) revert InvalidCondition();
        if (c.resolved) revert ConditionResolved();
        if (payouts[0] + payouts[1] != 1) revert InvalidPayout();

        c.resolved = true;
        c.yesPayout = payouts[0];
        c.noPayout = payouts[1];
        emit PayoutReported(conditionId, payouts[0], payouts[1]);
    }

    /// @notice Сжечь winning position и забрать collateral
    function redeemPositions(bytes32 conditionId, uint8 outcomeIndex) external returns (uint256 payout) {
        if (outcomeIndex > 1) revert InvalidPayout();
        Condition storage c = conditions[conditionId];
        if (!c.resolved) revert ConditionNotResolved();

        bytes32 positionId = getPositionId(conditionId, outcomeIndex);
        uint256 balance = balanceOf[msg.sender][positionId];
        if (balance == 0) revert InsufficientBalance();

        uint256 numerator = outcomeIndex == 0 ? c.yesPayout : c.noPayout;
        payout = balance * numerator;

        balanceOf[msg.sender][positionId] = 0;

        if (payout > 0) {
            collateral.safeTransfer(msg.sender, payout);
        }
        emit PositionRedeemed(msg.sender, conditionId, outcomeIndex, balance, payout);
    }

    // ============================================================
    // Views
    // ============================================================

    function getCondition(bytes32 conditionId) external view returns (Condition memory) {
        return conditions[conditionId];
    }
}
