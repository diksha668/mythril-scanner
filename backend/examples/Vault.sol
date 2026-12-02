// SPDX-License-Identifier: MIT
// Deliberately vulnerable contract for testing the API. Do NOT deploy.
pragma solidity 0.8.20;

contract Vault {
    mapping(address => uint256) public balances;

    function deposit() external payable {
        balances[msg.sender] += msg.value;
    }

    // Reentrancy: external call before the state update (SWC-107).
    function withdraw() external {
        uint256 amount = balances[msg.sender];
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "transfer failed");
        balances[msg.sender] = 0;
    }

    // Anyone can destroy the contract (SWC-106).
    function kill() external {
        selfdestruct(payable(msg.sender));
    }
}
