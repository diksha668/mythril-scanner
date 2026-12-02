// SPDX-License-Identifier: MIT
// Fixed version of Vault.sol, for trying the "Fix check" feature.
pragma solidity 0.8.20;

contract Vault {
    address private immutable owner = msg.sender;
    mapping(address => uint256) public balances;

    function deposit() external payable {
        balances[msg.sender] += msg.value;
    }

    // State is updated before the external call (Checks-Effects-Interactions).
    function withdraw() external {
        uint256 amount = balances[msg.sender];
        balances[msg.sender] = 0;
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "transfer failed");
    }

    // Only the owner can destroy the contract.
    function kill() external {
        require(msg.sender == owner, "not owner");
        selfdestruct(payable(msg.sender));
    }
}
